""" Tests for bulk grade views """
from unittest.mock import Mock, patch

import ddt
import lms.djangoapps.grades.api as grades_api
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from opaque_keys.edx.keys import CourseKey
from student.models import CourseAccessRole, CourseEnrollment, Profile, ProgramCourseEnrollment

from bulk_grades.api import GradeCSVProcessor


class ViewTestsMixin:
    """ Mixin for common test setup """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.password = 'password'
        cls.course_id = 'course-v1:testX+sg101+2019'
        cls.staff = User.objects.create_user(username='staff@example.com', password=cls.password)
        CourseAccessRole.objects.create(user=cls.staff, course_id=CourseKey.from_string(cls.course_id), role='staff')
        cls.subsections = list(grades_api.graded_subsections_for_course_id(cls.course_id))
        cls.subsection_short_ids = [subsection.location.block_id[:8] for subsection in cls.subsections]
        cls.learners = cls._make_enrollments()
        cls.audit_learner, cls.verified_learner, cls.masters_learner = cls.learners

    @classmethod
    def _make_enrollments(cls):
        return [cls._make_enrollment(name, name) for name in ['audit', 'verified', 'masters']]

    @classmethod
    def _make_enrollment(cls, name, mode):
        user = User.objects.create(username='%s@example.com' % name, password=cls.password)
        Profile.objects.create(user=user, name=name)
        enroll = CourseEnrollment.objects.create(course_id=cls.course_id, user=user, mode=mode)
        if mode == 'masters':
            ProgramCourseEnrollment.objects.create(course_enrollment=enroll)
        return user


class GradeImportExportViewTests(ViewTestsMixin, TestCase):

    @patch('lms.djangoapps.grades.api.CourseGradeFactory.read', return_value=Mock(percent=0.50))
    def test_get(self, mock_grade_factory):
        # Create a user who has an inactive enrollment in the course
        inactive_learner = self._make_enrollment('inactive_learner', 'masters')
        course_enrollment = CourseEnrollment.objects.get(course_id=self.course_id, user=inactive_learner)
        course_enrollment.is_active = False
        course_enrollment.save()

        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(reverse('bulk_grades', args=[self.course_id]))
        self.assertEqual(response.status_code, 200)
        data = [row for row in response.streaming_content]
        self.assertEqual(len(data), 4)
        # The inactive user should not be included in the grade CSV export
        for row in data:
            self.assertNotIn(inactive_learner.username, str(row))

    @patch('lms.djangoapps.grades.api.CourseGradeFactory.read', return_value=Mock(percent=0.50))
    def test_get_filter_role(self, mock_grade_factory):
        role_to_exclude = 'ROLE_TO_EXCLUDE'
        CourseAccessRole.objects.create(
            user=self.audit_learner,
            course_id=self.course_id,
            role=role_to_exclude
        )
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(
            reverse('bulk_grades', args=[self.course_id]),
            {'excludedCourseRoles': [role_to_exclude]},
        )
        self.assertEqual(response.status_code, 200)
        data = [row for row in response.streaming_content]
        # audit_learner should not be included in the grade CSV export
        for row in data:
            self.assertNotIn(self.audit_learner.username, str(row))

    @patch('lms.djangoapps.grades.api.CourseGradeFactory.read', return_value=Mock(percent=0.50))
    @patch.object(GradeCSVProcessor, 'load')
    def test_get_history_filters_columns(self, csv_load, mock_grade_factory):
        # A stored import that changed no subsection
        csv_load.return_value = GradeCSVProcessor(course_id=self.course_id)

        # When I request the bulk grade history (error_id set in query)
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(f'{reverse("bulk_grades", args=[self.course_id])}?error_id=1')

        # The export leaves out the unmodified subsection columns
        self.assertEqual(response.status_code, 200)
        header = next(iter(response.streaming_content)).decode('utf8')
        self.assertIn('user_id', header)
        for short_id in self.subsection_short_ids:
            self.assertNotIn(short_id, header)

    def test_post(self):
        csv_content = 'user_id,username,course_id,track,cohort'
        csv_content += ',new_override-' + self.subsection_short_ids[0]
        csv_content += ',new_override-' + self.subsection_short_ids[1] + '\n'
        csv_content += ','.join([str(self.audit_learner.id), self.audit_learner.username, self.course_id, '', '', '1', ''])
        csv_content += '\n'
        csv_content += ','.join([str(self.verified_learner.id), self.verified_learner.username, self.course_id, '', '', '', '1'])
        csv_content += '\n'
        csv_content += ','.join([str(self.masters_learner.id), self.masters_learner.username, self.course_id, '', '', '1', '1'])
        csv_content += '\n'
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.post(
            reverse('bulk_grades', args=[self.course_id]),
            {'csv': csv_file},
        )
        self.assertEqual(response.status_code, 200)
        self.assertDictEqual(
            response.json(),
            {
                'saved': 3,
                'error_messages': [],
                'can_commit': False,
                'error_rows': [],
                'waiting': False,
                'processed': 3,
                'saved_error_id': None,
                'percentage': '100.0%',
                'total': 3,
                'result_id': None
            }
        )

    @patch('lms.djangoapps.grades.api.override_subsection_grade')
    @patch.object(GradeCSVProcessor, 'load')
    def test_post_ignores_error_id(self, csv_load, mock_override):
        # A second staff user on the course imports with a stored operation's error_id in the URL
        other_staff = User.objects.create_user(username='other-staff', password=self.password)
        CourseAccessRole.objects.create(
            user=other_staff, course_id=CourseKey.from_string(self.course_id), role='staff',
        )
        csv_content = (
            'user_id,username,course_id,track,cohort,new_override-' + self.subsection_short_ids[0] + '\n'
            + ','.join([str(self.audit_learner.id), self.audit_learner.username, self.course_id, '', '', '1'])
            + '\n'
        )
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        self.client.login(username=other_staff.username, password=self.password)
        response = self.client.post(
            f'{reverse("bulk_grades", args=[self.course_id])}?error_id=1',
            {'csv': csv_file},
        )

        # The import runs on a fresh processor and is recorded as the requester's
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['saved'], 1)
        csv_load.assert_not_called()
        mock_override.assert_called_once()
        self.assertEqual(mock_override.call_args.kwargs['overrider'], other_staff)

    def test_post_no_grades(self):
        """
        Uploading a file with a blank override column must report that nothing changed,
        rather than a successful import.
        """
        csv_content = 'user_id,username,course_id,track,cohort'
        csv_content += ',new_override-' + self.subsection_short_ids[0]
        csv_content += ',new_override-' + self.subsection_short_ids[1] + '\n'
        for learner in (self.audit_learner, self.verified_learner, self.masters_learner):
            csv_content += ','.join([str(learner.id), learner.username, self.course_id, '', '', '', ''])
            csv_content += '\n'
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.post(
            reverse('bulk_grades', args=[self.course_id]),
            {'csv': csv_file},
        )
        self.assertEqual(response.status_code, 200)
        self.assertDictEqual(
            response.json(),
            {
                'saved': 0,
                'error_messages': [
                    'No grades were changed. Enter grades in a "new_override" column and upload the file again.'
                ],
                'can_commit': False,
                'error_rows': [],
                'waiting': False,
                'processed': 0,
                'saved_error_id': None,
                'percentage': '0.0%',
                'total': 3,
                'result_id': None
            }
        )

    def test_post_row_error_reports_line_number(self):
        """
        A row-level error names the line it came from, unlike a file-level one. The number
        is the CSV line, so the first data row is line 2 rather than line 1.
        """
        csv_content = 'user_id,username,course_id,track,cohort'
        csv_content += ',new_override-' + self.subsection_short_ids[0]
        csv_content += ',new_override-' + self.subsection_short_ids[1] + '\n'
        csv_content += ','.join([
            str(self.audit_learner.id), self.audit_learner.username,
            'course-v1:Some+Other+Course', '', '', '1', '',
        ]) + '\n'
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.post(
            reverse('bulk_grades', args=[self.course_id]),
            {'csv': csv_file},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            data['error_messages'],
            [f'Wrong course id course-v1:Some+Other+Course != {self.course_id} (on line 2)'],
        )
        self.assertEqual(data['saved'], 0)

    def test_post_row_errors_report_every_line(self):
        """
        Several rows failing the same way are named together, and pluralised.
        """
        csv_content = 'user_id,username,course_id,track,cohort'
        csv_content += ',new_override-' + self.subsection_short_ids[0]
        csv_content += ',new_override-' + self.subsection_short_ids[1] + '\n'
        for learner in (self.audit_learner, self.verified_learner):
            csv_content += ','.join([
                str(learner.id), learner.username, 'course-v1:Some+Other+Course', '', '', '1', '',
            ]) + '\n'
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.post(
            reverse('bulk_grades', args=[self.course_id]),
            {'csv': csv_file},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()['error_messages'],
            [f'Wrong course id course-v1:Some+Other+Course != {self.course_id} (on lines 2, 3)'],
        )

    def test_post_error(self):
        # Given bad CSV content
        csv_content = 'bad'
        csv_file = SimpleUploadedFile('test_file.csv', csv_content.encode('utf8'), content_type='text/csv')

        # When I post the file
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.post(
            reverse('bulk_grades', args=[self.course_id]),
            {'csv': csv_file},
        )

        # Then I get an error response back
        self.assertEqual(response.status_code, 200)
        self.assertDictEqual(
            response.json(),
            {
                'saved': 0,
                'error_messages': ['Missing column: user_id'],
                'can_commit': False,
                'error_rows': [],
                'waiting': False,
                'processed': 0,
                'saved_error_id': None,
                'percentage': '0.0%',
                'total': 0,
                'result_id': None
            }
        )


class GradeOperationHistoryViewTests(ViewTestsMixin, TestCase):

    @patch.object(GradeCSVProcessor, 'get_committed_history')
    def test_get(self, mock_get_history):
        mocked_value = 'This is the history of overrrides'
        mock_get_history.return_value = mocked_value
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(reverse('bulk_grades.history', args=[self.course_id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), mocked_value)


class InterventionsExportViewTests(ViewTestsMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.masters_learner_2 = cls._make_enrollment('masters2', 'masters')
        cls.learner_api_client_patcher = patch('bulk_grades.api.LearnerAPIClient')
        cls.mocked_learner_api_client = cls.learner_api_client_patcher.start()
        user_data = {'videos_overall': 12, 'videos_last_week': 0, 'problems_overall': 10,
                     'problems_last_week': 5, 'correct_problems_overall': 66, 'correct_problems_last_week': 44,
                     'problems_attempts_overall': 233, 'problems_attempts_last_week': 221,
                     'correct_problems_attempts_overall': 101, 'correct_problems_attempts_last_week': 99,
                     'forum_posts_overall': 2, 'forum_posts_last_week': 0, 'date_last_active': 2}
        cls.data = {
                'audit@example.com': user_data,
                'masters@example.com': user_data,
                'masters2@example.com': user_data,
        }
        cls.mocked_learner_api_client.return_value.courses.return_value.intervention.return_value.get.return_value = \
            cls.data

    @patch('lms.djangoapps.grades.api.CourseGradeFactory.read', return_value=Mock(percent=0.50))
    def test_get(self, mock_grade_factory):
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(reverse('interventions', args=[self.course_id]))
        self.assertEqual(response.status_code, 200)
        data = [row for row in response.streaming_content]
        self.assertEqual(len(data), 3)


@ddt.ddt
class GradebookAccessTests(ViewTestsMixin, TestCase):
    """
    Only users with gradebook access to the course reach the bulk grades views.
    """

    ENDPOINTS = (
        ('get', 'bulk_grades'),
        ('post', 'bulk_grades'),
        ('get', 'bulk_grades.history'),
        ('get', 'interventions'),
    )

    def _request(self, method, url_name, course_id=None):
        url = reverse(url_name, args=[course_id or self.course_id])
        if method == 'post':
            csv_content = (
                'user_id,username,course_id,track,cohort,new_override-' + self.subsection_short_ids[0] + '\n'
                + ','.join([str(self.audit_learner.id), self.audit_learner.username, self.course_id, '', '', '99'])
                + '\n'
            )
            csv_file = SimpleUploadedFile('grades.csv', csv_content.encode('utf8'), content_type='text/csv')
            return self.client.post(url, {'csv': csv_file})
        return self.client.get(url)

    def _make_user(self, username, role=None, course_id=None, **kwargs):
        user = User.objects.create_user(username=username, password=self.password, **kwargs)
        if role:
            CourseAccessRole.objects.create(
                user=user, course_id=CourseKey.from_string(course_id or self.course_id), role=role,
            )
        return user

    @ddt.data(*ENDPOINTS)
    @ddt.unpack
    @patch('lms.djangoapps.grades.api.override_subsection_grade')
    def test_anonymous(self, method, url_name, mock_override):
        response = self._request(method, url_name)
        self.assertEqual(response.status_code, 403)
        mock_override.assert_not_called()

    @ddt.data(*ENDPOINTS)
    @ddt.unpack
    @patch('lms.djangoapps.grades.api.override_subsection_grade')
    def test_learner_without_role(self, method, url_name, mock_override):
        self.audit_learner.set_password(self.password)
        self.audit_learner.save()
        self.client.login(username=self.audit_learner.username, password=self.password)
        response = self._request(method, url_name)
        self.assertEqual(response.status_code, 403)
        mock_override.assert_not_called()

    @ddt.data(*ENDPOINTS)
    @ddt.unpack
    @patch('lms.djangoapps.grades.api.override_subsection_grade')
    def test_staff_of_another_course(self, method, url_name, mock_override):
        other = self._make_user('other-staff', role='staff', course_id='course-v1:otherX+o101+2019')
        self.client.login(username=other.username, password=self.password)
        response = self._request(method, url_name)
        self.assertEqual(response.status_code, 403)
        mock_override.assert_not_called()

    @ddt.data(
        ('instructor', {}),
        ('staff', {}),
        (None, {'is_staff': True}),
    )
    @ddt.unpack
    @patch('lms.djangoapps.grades.api.CourseGradeFactory.read', return_value=Mock(percent=0.50))
    def test_allowed(self, role, user_kwargs, mock_grade_factory):
        user = self._make_user('allowed', role=role, **user_kwargs)
        self.client.login(username=user.username, password=self.password)
        for method, url_name in self.ENDPOINTS:
            with patch('bulk_grades.api.LearnerAPIClient'):
                response = self._request(method, url_name)
            self.assertEqual(response.status_code, 200, (method, url_name))

    @patch.object(GradeCSVProcessor, 'load')
    def test_error_id_from_another_course(self, csv_load):
        csv_load.return_value.course_id = 'course-v1:otherX+o101+2019'
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(f'{reverse("bulk_grades", args=[self.course_id])}?error_id=1')
        self.assertEqual(response.status_code, 403)
        csv_load.return_value.filtered_column_headers.assert_not_called()

    @ddt.data('999999', 'not-a-number')
    def test_error_id_not_found(self, error_id):
        self.client.login(username=self.staff.username, password=self.password)
        response = self.client.get(f'{reverse("bulk_grades", args=[self.course_id])}?error_id={error_id}')
        self.assertEqual(response.status_code, 404)
