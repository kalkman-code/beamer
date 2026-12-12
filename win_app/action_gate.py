"""What the screens show of a saved action while Beam and the desktop actions are off.

feature_flags.BEAM_ENABLED is read at call time, so a test can switch it. A saved job of an action kind
stays in the profile untouched; these helpers only decide how it is displayed.
"""

from core import feature_flags

ACTION_KINDS = ("wrap", "next", "previous", "desktop", "shell")


def hidden_kind(kind):
    """True for a saved zone job kind that is not offered or shown now."""
    return kind in ACTION_KINDS and not feature_flags.action_runs(kind)


def shown_job(job):
    """The job a screen displays: a saved action job reads as Blocked (None) while actions are off."""
    return None if isinstance(job, dict) and hidden_kind(job.get("kind")) else job
