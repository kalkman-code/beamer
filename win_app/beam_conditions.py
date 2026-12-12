"""Typed defaults for the Beam condition editor's local-time controls."""


def time_values(condition):
    start = condition.get("is", 540)
    end = condition.get("end", 1020)
    if condition.get("kind") != "local_time" or type(start) is not int or not 0 <= start < 1440:
        start = 540
    if type(end) is not int or not 0 <= end < 1440:
        end = 1020
    return start, end
