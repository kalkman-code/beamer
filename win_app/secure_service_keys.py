from core import i18n, protocol, secure_approval, secure_grants
from core.secure_approval import ServiceSide
from core.secure_desktop import GrantPolicy
from core.secure_grants import Pair, ServiceGrantPolicy
import secure_worker as worker


def _require_admin():
    worker.require_installed_binary()
    if not worker.shell32.IsUserAnAdmin():
        raise PermissionError("Administrator approval is required")


def _snapshot(encrypted):
    return worker.decode_grant(encrypted, ServiceGrantPolicy) if encrypted is not None else None


def _save(payload):
    worker.write_grant(payload)
    return [p["id"] for p in payload["peers"]] if payload else []


class ProtectedApproval:
    def __init__(self, source, driver):
        worker.require_enabled()
        _require_admin()
        self._source = worker.require_plain_path(source)
        self._revision = worker.read_sealed_grant(missing_ok=True)
        previous = _snapshot(self._revision)
        settings = worker.read_json(self._source)
        self.pair = Pair.at_pc(settings, driver)
        if previous is not None and (previous["machine_id"] != self.pair.pc
                                     or previous["source_settings"] != str(self._source)):
            raise ValueError("grant source changed")
        self.language = settings.get("language")
        self.name = next((peer.get("name") for peer in settings["peers"]
                          if peer.get("id") == driver and protocol.valid_name(peer.get("name"))), None)

    def commit(self, grant):
        worker.require_enabled()
        _require_admin()
        current = worker.read_sealed_grant(missing_ok=True)
        if current != self._revision:
            raise ValueError("service grants changed during approval")
        settings = worker.read_json(self._source)
        payload = secure_grants.approve(_snapshot(current), settings, self._source, worker.own_name(settings), grant)
        return _save(payload)


def approve(source, driver, *, show=None):
    approval = ProtectedApproval(source, driver)
    i18n.install(approval.language if isinstance(approval.language, str) else "auto")
    if show is None:
        from secure_approval_win import show
    side = ServiceSide(approval.pair, approval.commit)
    side.start()
    try:
        show(side, approval.name)
    finally:
        side.cancel()
        side.join()
    if side.view().state != secure_approval.DONE:
        raise PermissionError("The approval was not completed")
    return side.result


def revoke(driver):
    _require_admin()
    return _save(secure_grants.revoke(_snapshot(worker.read_sealed_grant()), driver))


def retire_legacy():
    _require_admin()
    retired = []
    try:
        encrypted = worker.read_sealed_grant(missing_ok=True)
    except ValueError:
        encrypted = b""
    if encrypted is None:
        return {"kept": [], "retired": retired}
    for policy_type in (ServiceGrantPolicy, GrantPolicy) if encrypted else ():
        try:
            found = [p["id"] for p in worker.decode_grant(encrypted, policy_type)["peers"]]
        except (OSError, ValueError):
            continue
        if policy_type is ServiceGrantPolicy:
            return {"kept": found, "retired": retired}
        retired = found
    worker.write_grant(None)
    return {"kept": [], "retired": retired}


def grant_source():
    _require_admin()
    encrypted = worker.read_sealed_grant()
    try:
        return _snapshot(encrypted)["source_settings"]
    except ValueError:
        return worker.decode_grant(encrypted, GrantPolicy)["source_settings"]


def firewall_scope():
    worker.require_enabled()
    _require_admin()
    return worker.scope_from(_snapshot(worker.read_sealed_grant()), ServiceGrantPolicy)


def load_policy():
    from secure_service_host import is_system
    worker.require_enabled()
    worker.require_installed_binary()
    if not is_system():
        raise PermissionError("Secure input requires the service identity")
    encrypted = worker.read_sealed_grant()
    payload = _snapshot(encrypted)
    active = True

    def check_store():
        nonlocal active
        if active:
            active = False
            active = worker.read_sealed_grant() == encrypted
        if not active:
            raise PermissionError("service grants changed")

    return worker.policy_from(payload, ServiceGrantPolicy, check_store=check_store)
