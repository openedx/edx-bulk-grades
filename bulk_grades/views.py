"""
CSV import/export API for grades.
"""

import datetime
import logging

from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.views.generic import View
from opaque_keys import InvalidKeyError
from opaque_keys.edx.keys import CourseKey
from super_csv.models import CSVOperation

from . import api
from .permissions import has_gradebook_access

log = logging.getLogger(__name__)


def check_gradebook_access(request, course_id):
    """
    Raise PermissionDenied if the requesting user may not use the gradebook
    of ``course_id``.
    """
    # Anonymous users get a 403 too: session authentication has no
    # WWW-Authenticate scheme to send with a 401.
    try:
        course_key = CourseKey.from_string(course_id)
    except InvalidKeyError as exc:
        raise Http404 from exc
    if not has_gradebook_access(request.user, course_key):
        raise PermissionDenied


class GradeOnlyExport(View):
    """
    CSV Export of grade information only. To be used by both bulk grade export and interventions.
    """

    def __init__(self, **kwargs):
        """
        Configure initial state.
        """
        super().__init__(**kwargs)
        self.processor = None
        self.extra_filename = ''

    def get_export_iterator(self, request):
        """
        Return an iterator appropriate for a streaming response.
        """
        return []

    def initialize_processor(self, request, course_id):
        """
        Abstract method to initialize processor particular to the class.

        Subclasses end the request by raising, eg. PermissionDenied or Http404.
        """

    def dispatch(self, request, course_id, *args, **kwargs):  # pylint: disable=arguments-differ
        """
        Dispatch django request.
        """
        check_gradebook_access(request, course_id)
        self.initialize_processor(request, course_id)
        return super().dispatch(request, course_id, *args, **kwargs)

    def get_export_filename(self, course_id):
        """
        Create filename for export
        """
        filename_elements = [course_id]

        if self.extra_filename:
            filename_elements.append(self.extra_filename)
        filename_elements.append(datetime.datetime.utcnow().isoformat())

        return '-'.join(filename_elements) + '.csv'

    def get(self, request, course_id, *args, **kwargs):
        """
        Export grades in CSV format.

        GET arguments:
        track: name of enrollment mode
        cohort: name of cohort
        subsection: block id of graded subsection
        """
        iterator = self.get_export_iterator(request)
        filename = self.get_export_filename(course_id)

        response = StreamingHttpResponse(iterator, content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        log.info('Exporting %s CSV for %s', course_id, self.__class__)
        return response


class GradeImportExport(GradeOnlyExport):
    """
    CSV Grade import/export view.
    """

    def post(self, request, course_id, *args, **kwargs):
        """
        Import grades from a CSV file.
        """
        result_id = request.POST.get('result_id', None)
        if result_id:
            results = self.processor.get_deferred_result(result_id)
            if results.ready():
                data = results.get()
                log.info('Got results from celery %r', data)
            else:
                data = {'waiting': True, 'result_id': result_id}
                log.info('Still waiting for %s', result_id)
        else:
            the_file = request.FILES['csv']
            self.processor.process_file(the_file, autocommit=True)
            data = self.processor.status()
            data['error_messages'] = []
            for error_message, rows in self.processor.error_messages.items():
                # super_csv numbers data rows from 1 and uses 0 for an error about the file
                # as a whole, which has no line to point at. Only append line numbers for
                # errors that actually have one, so a file-level message is not reported
                # against the header row.
                line_numbers = [str(line_number+1) for line_number in rows if line_number]
                new_message = error_message
                if line_numbers:
                    is_plural = 's' if len(line_numbers) > 1 else ''
                    new_message = f'{error_message} (on line{is_plural} {", ".join(line_numbers)})'

                data['error_messages'].append(new_message)

            log.info('Processed file %s for %s -> %s saved, %s processed, %s error. (async=%s)',
                     the_file.name,
                     course_id,
                     data.get('saved', 0),
                     data.get('total', 0),
                     len(data.get('error_rows', [])),
                     data.get('waiting', False))
        return JsonResponse(data)

    def get_export_iterator(self, request):
        """
        Create an iterator for exporting grade data.
        """
        return self.processor.get_iterator(error_data=bool(request.GET.get('error_id', '')))

    def initialize_processor(self, request, course_id):
        """
        Initialize GradeCSVProcessor.
        """
        operation_id = request.GET.get('error_id', '')
        # Only an export reloads a stored operation.  An import always starts a fresh
        # processor for the requester, so it is never saved as another user's upload.
        if operation_id and request.method == 'GET':
            try:
                self.processor = api.GradeCSVProcessor.load(operation_id)
            except (CSVOperation.DoesNotExist, ValueError) as exc:
                # ValueError: a non-numeric id, or an operation saved by another processor class.
                raise Http404 from exc
            if self.processor.course_id != course_id:
                raise PermissionDenied
            self.processor.columns = self.processor.filtered_column_headers()
            self.extra_filename = 'graded-results'
        else:
            assignment_grade_max = request.GET.get('assignmentGradeMax')
            assignment_grade_min = request.GET.get('assignmentGradeMin')
            course_grade_min = request.GET.get('courseGradeMin')
            course_grade_max = request.GET.get('courseGradeMax')
            self.processor = api.GradeCSVProcessor(
                course_id=course_id,
                user_id=request.user.id,
                track=request.GET.get('track'),
                cohort=request.GET.get('cohort'),
                subsection=request.GET.get('assignment'),
                assignment_type=request.GET.get('assignmentType'),
                subsection_grade_max=(float(assignment_grade_max)
                                      if assignment_grade_max else None),
                subsection_grade_min=(float(assignment_grade_min)
                                      if assignment_grade_min else None),
                course_grade_min=(float(course_grade_min) if course_grade_min else None),
                course_grade_max=(float(course_grade_max) if course_grade_max else None),
                excluded_course_roles=request.GET.getlist('excludedCourseRoles'),
                active_only=True,
            )


class GradeOperationHistoryView(View):
    """
    Collection View for history of grade override file uploads.
    """

    def dispatch(self, request, course_id, *args, **kwargs):  # pylint: disable=arguments-differ
        """
        Dispatch django request.
        """
        check_gradebook_access(request, course_id)
        return super().dispatch(request, course_id, *args, **kwargs)

    def get(self, request, course_id):
        """
        Get all previous times grades have been overwritten for this course.
        """
        processor = api.GradeCSVProcessor(
            course_id=course_id,
            _user=request.user
        )
        history = processor.get_committed_history()
        return JsonResponse(history, safe=False)


class InterventionsExport(GradeOnlyExport):
    """
    Interventions export view.
    """

    extra_filename = 'intervention'

    def get_export_iterator(self, request):
        """
        Create an iterator for exporting intervention data.
        """
        return self.processor.get_iterator()

    def initialize_processor(self, request, course_id):
        """
        Initialize InterventionCSVProcessor.
        """
        assignment_grade_max = request.GET.get('assignmentGradeMax')
        assignment_grade_min = request.GET.get('assignmentGradeMin')
        course_grade_min = request.GET.get('courseGradeMin')
        course_grade_max = request.GET.get('courseGradeMax')

        self.processor = api.InterventionCSVProcessor(
            course_id=course_id,
            _user=request.user,
            cohort=request.GET.get('cohort'),
            subsection=request.GET.get('assignment'),
            assignment_type=request.GET.get('assignmentType'),
            subsection_grade_min=(float(assignment_grade_min)
                                  if assignment_grade_min else None),
            subsection_grade_max=(float(assignment_grade_max)
                                  if assignment_grade_max else None),
            course_grade_min=(float(course_grade_min) if course_grade_min else None),
            course_grade_max=(float(course_grade_max) if course_grade_max else None)
        )
