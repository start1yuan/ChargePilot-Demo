class UserCancelled(Exception):
    pass


class UserPaused(Exception):
    pass


def check_active(run):
    if run.cancel_requested:
        raise UserCancelled()
    if run.pause_requested:
        raise UserPaused()
