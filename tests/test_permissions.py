""" Tests for the bulk grades access checks """
from unittest.mock import Mock, patch

import ddt
from django.contrib.auth.models import AnonymousUser, User
from django.http import Http404
from django.test import TestCase, override_settings
from opaque_keys.edx.keys import CourseKey

from bulk_grades.permissions import VIEW_CCX_COACH_DASHBOARD, has_gradebook_access

MASTER_COURSE_KEY = CourseKey.from_string('course-v1:testX+sg101+2019')


def _ccx_key():
    """
    A stand-in for a CCXLocator: the ccx-keys package is not installed here.
    """
    return Mock(ccx='1', to_course_locator=Mock(return_value=MASTER_COURSE_KEY))


def _roles(**has_user):
    """
    Patch the three course roles; ``has_user`` maps a role name to whether it has the user.
    """
    patches = []
    for name in ('CourseCcxCoachRole', 'CourseStaffRole', 'CourseInstructorRole'):
        role = Mock()
        role.return_value.has_user.return_value = has_user.get(name, False)
        patches.append(patch(f'bulk_grades.permissions.{name}', role))
    return patches


@ddt.ddt
@override_settings(CUSTOM_COURSES_EDX=True)
class CcxGradebookAccessTests(TestCase):
    """
    The CCX branch of has_gradebook_access.
    """

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username='coach', password='password')
        self.master_course = Mock(enable_ccx=True)
        get_course = patch('bulk_grades.permissions.get_course_by_id', return_value=self.master_course)
        get_course.start()
        self.addCleanup(get_course.stop)
        # By default the user is the named coach of the CCX under test.
        get_ccx = patch('bulk_grades.permissions.get_ccx_by_ccx_id', return_value=Mock())
        get_ccx.start()
        self.addCleanup(get_ccx.stop)

    def _check(self, **has_user):
        patches = _roles(**has_user)
        for role_patch in patches:
            role_patch.start()
            self.addCleanup(role_patch.stop)
        return has_gradebook_access(self.user, _ccx_key())

    @ddt.data('CourseStaffRole', 'CourseInstructorRole')
    def test_ccx_role_allows(self, role):
        assert self._check(**{role: True})

    def test_coach_of_this_ccx(self):
        with patch('bulk_grades.permissions.get_ccx_by_ccx_id', return_value=Mock()) as get_ccx:
            assert self._check(CourseCcxCoachRole=True)
        get_ccx.assert_called_once_with(self.master_course, self.user, '1')

    def test_coach_of_another_ccx(self):
        # The coach role on the master course alone does not reach a CCX someone else coaches.
        with patch('bulk_grades.permissions.get_ccx_by_ccx_id', return_value=None):
            assert not self._check(CourseCcxCoachRole=True)

    def test_named_coach_without_coach_role(self):
        with patch('bulk_grades.permissions.get_ccx_by_ccx_id', return_value=Mock()):
            assert not self._check()

    def test_no_role(self):
        assert not self._check()

    def test_global_staff(self):
        self.user.is_staff = True
        assert self._check()

    def test_inactive_global_staff(self):
        self.user.is_staff = True
        self.user.is_active = False
        assert not self._check(CourseCcxCoachRole=True)

    def test_master_course_staff_permission(self):
        with patch.object(User, 'has_perm', return_value=True) as has_perm:
            assert self._check()
        has_perm.assert_called_once_with(VIEW_CCX_COACH_DASHBOARD, self.master_course)

    @override_settings(CUSTOM_COURSES_EDX=False)
    def test_ccx_disabled_on_the_site(self):
        assert not self._check(CourseCcxCoachRole=True)

    def test_ccx_disabled_on_the_master_course(self):
        self.master_course.enable_ccx = False
        assert not self._check(CourseCcxCoachRole=True)

    def test_master_course_missing(self):
        with patch('bulk_grades.permissions.get_course_by_id', side_effect=Http404):
            assert not self._check(CourseCcxCoachRole=True)


class GradebookAccessTests(TestCase):
    """
    The regular-course branch of has_gradebook_access.
    """

    def test_anonymous(self):
        assert not has_gradebook_access(AnonymousUser(), MASTER_COURSE_KEY)

    @patch('bulk_grades.permissions.has_course_author_access', return_value=True)
    def test_course_author_access(self, mock_access):
        user = User.objects.create_user(username='author', password='password')
        assert has_gradebook_access(user, MASTER_COURSE_KEY)
        mock_access.assert_called_once_with(user, MASTER_COURSE_KEY)
