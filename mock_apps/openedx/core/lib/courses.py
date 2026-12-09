"""
Stand-in for openedx.core.lib.courses.
"""
from django.http import Http404


def get_course_by_id(course_key, depth=0):
    raise Http404(f'Course not found: {course_key}')
