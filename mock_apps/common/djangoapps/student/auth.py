"""
Stand-ins for the access helpers in common.djangoapps.student.auth.
"""
from common.djangoapps.student.roles import CourseInstructorRole, CourseStaffRole


def is_ccx_course(course_key):
    return getattr(course_key, 'ccx', None) is not None


def has_course_author_access(user, course_key):
    if not user.is_active:
        return False
    return (
        user.is_staff
        or CourseStaffRole(course_key).has_user(user)
        or CourseInstructorRole(course_key).has_user(user)
    )
