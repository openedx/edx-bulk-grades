"""
Access checks for the bulk grades views.
"""

from common.djangoapps.student.auth import has_course_author_access, is_ccx_course
from common.djangoapps.student.roles import CourseCcxCoachRole, CourseInstructorRole, CourseStaffRole
from django.conf import settings
from django.http import Http404
from lms.djangoapps.ccx.permissions import VIEW_CCX_COACH_DASHBOARD
from lms.djangoapps.ccx.utils import get_ccx_by_ccx_id
from openedx.core.lib.courses import get_course_by_id


def has_gradebook_access(user, course_key):
    """
    Return True if ``user`` may read and change grades in ``course_key``.

    For a regular course this is course author access, as the LMS gradebook
    REST API that the Gradebook MFE also calls requires.  For a CCX it follows
    the legacy CCX coach dashboard: master course staff, the coach of this
    CCX, or staff and instructors of the CCX itself.
    """
    if not user.is_authenticated or not user.is_active:
        return False
    if is_ccx_course(course_key):
        return _has_ccx_gradebook_access(user, course_key)
    return has_course_author_access(user, course_key)


def _has_ccx_gradebook_access(user, course_key):
    """
    Return True if ``user`` may use the gradebook of the CCX ``course_key``.

    * ``CUSTOM_COURSES_EDX`` must be enabled.
    * The master course must have ``enable_ccx`` set.
    * The user must be global staff, have staff access to the master course,
      be the coach of this CCX (the CCX coach role on the master course and
      named as the CCX's coach), or hold the staff or instructor role on the
      CCX itself.  The coach role alone does not reach other coaches' CCXs.
    """
    if not getattr(settings, 'CUSTOM_COURSES_EDX', False):
        return False
    master_course_key = course_key.to_course_locator()
    try:
        master_course = get_course_by_id(master_course_key)
    except Http404:
        return False
    if not master_course.enable_ccx:
        return False
    return (
        user.is_staff
        or user.has_perm(VIEW_CCX_COACH_DASHBOARD, master_course)
        or (
            CourseCcxCoachRole(master_course_key).has_user(user)
            and get_ccx_by_ccx_id(master_course, user, course_key.ccx) is not None
        )
        or CourseStaffRole(course_key).has_user(user)
        or CourseInstructorRole(course_key).has_user(user)
    )
