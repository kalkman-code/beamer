"""Read-only view and layer geometry for the existing response diagnostic mode."""


def snapshot(control):
    def rect(value):
        return [value.origin.x, value.origin.y, value.size.width, value.size.height]

    def view_tree(view):
        layer = view.layer()
        result = dict(view=type(view).__name__, frame=rect(view.frame()),
                      hidden=bool(view.isHidden()), alpha=float(view.alphaValue()))
        if layer is not None:
            result["layer"] = dict(kind=type(layer).__name__, frame=rect(layer.frame()),
                                   hidden=bool(layer.isHidden()), opacity=float(layer.opacity()),
                                   masks=bool(layer.masksToBounds()),
                                   sublayers=len(layer.sublayers() or ()))
        if not view.isHidden():
            result["children"] = [view_tree(child) for child in view.subviews()]
        return result

    return dict(window_id=int(control.window.windowNumber()), page=control.page,
                document=view_tree(control.pages[control.page].documentView()))
