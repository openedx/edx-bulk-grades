"""
Stand-ins for the course roles in common.djangoapps.student.roles, backed by
the mock CourseAccessRole model.
"""
from student.models import CourseAccessRole


class CourseRole:
    ROLE = None

    def __init__(self, course_key):
        self.course_key = course_key

    def has_user(self, user):
        if not user.is_authenticated:
            return False
        return CourseAccessRole.objects.filter(user=user, course_id=self.course_key, role=self.ROLE).exists()


class CourseStaffRole(CourseRole):
    ROLE = 'staff'


class CourseInstructorRole(CourseRole):
    ROLE = 'instructor'


class CourseCcxCoachRole(CourseRole):
    ROLE = 'ccx_coach'
