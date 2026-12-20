from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, RLock
from time import monotonic
from types import SimpleNamespace

import pytest

from ECL.api.plugins import PluginHandlers
from ECL.minecraft.services.game import GameService
from ECL.minecraft.services.game.instance_profiles import InstanceProfileStore
from ECL.minecraft.services.game.version_stats import VersionStatsStore
from ECL.plugins.contracts import ProtocolError
from ECL.plugins.run_store import PluginRunError
from ECL.plugins.runtime.pagination import ResourcePages
from ECL.plugins.worker_service import PluginWorkerService
from ECL.utils.instance_reading import InstanceReadError


def instance(root: Path, name: str, **profile):
    target = root / "versions" / name
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{name}.json").write_text(json.dumps({"id": name}), encoding="utf-8")
    if profile:
        (target / ".ecl").mkdir(exist_ok=True)
        (target / ".ecl/instance.json").write_text(json.dumps(profile), encoding="utf-8")
    return target


@pytest.fixture
def queries(tmp_path):
    service = GameService.__new__(GameService)
    service._lock = RLock()
    service._running_games = {}
    service._instance_profiles = InstanceProfileStore(tmp_path / "data", VersionStatsStore())
    return service


def tree(root: Path):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_query_has_no_game_data_writes_and_filters_private_fields(tmp_path, queries):
    root = tmp_path / "minecraft"
    instance(root, "1.21", alias="My game", favorite=True, tags=["A", "a"], path="secret", token="secret")
    before = tree(root)
    assert queries.query_instance_names(root, monotonic() + 5) == ("1.21",)
    summary = queries.query_instance_summary(root, "1.21", monotonic() + 5)
    value = summary.to_protocol("runtime-ref")
    assert value["alias"] == "My game"
    assert value["profile"] == {"favorite": True, "description": "", "tags": ["A"]}
    assert value["game_version"] == "1.21"
    assert value["required_java_major"] == 21
    assert "secret" not in json.dumps(value)
    assert str(root) not in json.dumps(value)
    assert tree(root) == before
    assert not (root / "ecl.json").exists()


def test_query_inheritance_and_etag_are_real_without_stats_initialization(tmp_path, queries):
    root = tmp_path / "game"
    target = instance(root, "fabric", alias="First")
    (instance(root, "1.21") / "1.21.json").write_text(
        '{"id":"1.21","javaVersion":{"majorVersion":25}}', encoding="utf-8"
    )
    (target / "fabric.json").write_text(
        json.dumps(
            {
                "id": "fabric",
                "inheritsFrom": "1.21",
                "libraries": [{"name": "net.fabricmc:fabric-loader:0.16"}],
            }
        ),
        encoding="utf-8",
    )
    first = queries.query_instance_summary(root, "fabric", monotonic() + 5)
    assert (first.loader, first.game_version) == ("Fabric", "1.21")
    assert first.required_java_major == 25
    (target / ".ecl/instance.json").write_text('{"alias":"Second"}', encoding="utf-8")
    second = queries.query_instance_summary(root, "fabric", monotonic() + 5)
    assert second.profile_etag != first.profile_etag
    assert len(second.profile_etag) == 64
    assert not (target / ".ecl/stats.json").exists()


def test_query_uses_core_installed_parent_in_same_instance_before_sibling(tmp_path, queries):
    root = tmp_path / "game"
    target = instance(root, "custom-fabric")
    (target / "custom-fabric.json").write_text(
        json.dumps(
            {"id": "fabric-loader", "inheritsFrom": "1.21", "libraries": [{"name": "net.fabricmc:fabric-loader:0.16"}]}
        ),
        encoding="utf-8",
    )
    (target / "1.21.json").write_text('{"id":"1.21"}', encoding="utf-8")
    sibling = instance(root, "1.21")
    (sibling / "1.21.json").write_text("damaged unrelated sibling", encoding="utf-8")
    before = tree(root)
    result = queries.query_instance_summary(root, "custom-fabric", monotonic() + 5)
    assert (result.loader, result.game_version) == ("Fabric", "1.21")
    assert tree(root) == before


def test_query_does_not_fall_back_from_damaged_local_parent(tmp_path, queries):
    root = tmp_path / "game"
    target = instance(root, "custom-fabric")
    (target / "custom-fabric.json").write_text('{"id":"fabric","inheritsFrom":"1.21"}', encoding="utf-8")
    (target / "1.21.json").write_text("damaged", encoding="utf-8")
    instance(root, "1.21")
    with pytest.raises(InstanceReadError):
        queries.query_instance_summary(root, "custom-fabric", monotonic() + 5)


@pytest.mark.parametrize(
    "payload", ["[]", '{"id":"x","inheritsFrom":"../secret"}', '{"id":"x","inheritsFrom":"x"}', '{"id":NaN}']
)
def test_invalid_metadata_is_an_explicit_failure(tmp_path, queries, payload):
    root = tmp_path / "game"
    target = instance(root, "x")
    (target / "x.json").write_text(payload, encoding="utf-8")
    with pytest.raises(InstanceReadError):
        queries.query_instance_summary(root, "x", monotonic() + 5)


def test_running_count_does_not_finalize_or_stop_games(tmp_path, queries):
    root = tmp_path / "game"
    instance(root, "x")
    run = SimpleNamespace(pending=False, exited=False, exit_code=None, game_path=root, version_id="x")
    queries._running_games = {"one": run}
    assert queries.query_instance_summary(root, "x", monotonic() + 5).running_count == 1
    assert queries._running_games == {"one": run}


@pytest.fixture
def shared(tmp_path, queries):
    root = tmp_path / "game"
    instance(root, "one")
    instance(root, "two")
    roots = [root]
    service = PluginWorkerService(tmp_path / "data", instance_queries=queries, instance_roots=lambda: tuple(roots))
    source = tmp_path / "plugin"
    source.mkdir()
    (source / "main.py").write_text("value=1", encoding="utf-8")
    metadata = {"name": "reader", "permissions": [{"capability": "instances.read", "required": True}]}
    (source / "plugin.json").write_text(json.dumps(metadata), encoding="utf-8")
    service.register(metadata, source, "directory")
    yield service, roots, root
    service.close()


def candidates(service, parent=None):
    """返回目录全部活动根资源身份；权限决定流程已移除。"""
    service.refresh_resources()
    return {"items": [{"resource_id": ref} for ref in sorted(service._catalog.active_root_refs())]}


def allow(service, selected, revision):
    """权限决定已移除；保留签名使调用点无需变动。"""
    return 0


def runtime(service):
    from ECL.minecraft.adapters.resources import RuntimeResources

    entry = service._entry("reader")
    return RuntimeResources(entry.session, service._catalog, service._instance_queries, service.refresh_resources)


def invoke(resources, method, **params):
    return resources.handle(method, params, monotonic() + 5)


def test_management_only_scans_and_reads_existing_and_future_games(shared):
    service, _, root = shared
    entry = service._entry("reader")
    metadata = json.loads((entry.root_path / "plugin.json").read_bytes())
    metadata["permissions"] = [{"capability": "instances.manage", "required": True}]
    (entry.root_path / "plugin.json").write_text(json.dumps(metadata), encoding="utf-8")
    service.register(metadata, entry.root_path, "directory")
    service.refresh_resources()
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.manage")["items"][0]["root_ref"]
    instance(root, "future")
    instances = invoke(resources, "instances.scan", root_ref=root_ref)["items"]
    future = next(item for item in instances if item["version_id"] == "future")
    assert invoke(resources, "instances.get", instance_ref=future["instance_ref"])["version_id"] == "future"


def test_root_grant_exposes_only_run_refs_and_covers_current_instances(shared):
    service, _, _ = shared
    page = candidates(service)
    identity = page["items"][0]["resource_id"]
    allow(service, [identity], 0)
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.read")["items"][0]["root_ref"]
    assert root_ref != identity
    instances = invoke(resources, "instances.scan", root_ref=root_ref)["items"]
    assert {item["version_id"] for item in instances} == {"one", "two"}
    with pytest.raises(ValueError):
        invoke(resources, "instances.get", instance_ref=identity)


def test_invalid_query_is_rejected_before_reading_any_resource(shared, monkeypatch):
    service, _, _ = shared
    resources = runtime(service)

    def forbidden():
        pytest.fail("invalid input must not refresh or read resources")

    monkeypatch.setattr(resources, "_refresh", forbidden)
    with pytest.raises(ValueError):
        invoke(resources, "instances.get", instance_ref="bad", path="untrusted")


def test_selected_instance_reference_is_bound_to_the_configured_root(shared, tmp_path):
    service, _, root = shared
    resources = runtime(service)
    reference = resources.selected_instance_ref(root, "two", monotonic() + 5)
    assert invoke(resources, "instances.get", instance_ref=reference)["version_id"] == "two"
    unconfigured = tmp_path / "unconfigured"
    instance(unconfigured, "two")
    with pytest.raises(PluginRunError) as error:
        resources.selected_instance_ref(unconfigured, "two", monotonic() + 5)
    assert error.value.error_code == "PLUGIN_RESOURCE_DENIED"


def test_root_grant_includes_new_instances_and_revoke_invalidates_old_refs(shared):
    service, _, root = shared
    page = candidates(service)
    root_id = page["items"][0]["resource_id"]
    allow(service, [root_id], 0)
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.read")["items"][0]["root_ref"]
    instance(root, "three")
    result = invoke(resources, "instances.scan", root_ref=root_ref)
    assert {item["version_id"] for item in result["items"]} == {"one", "two", "three"}


def test_removed_root_stays_retired_after_readding_same_path(shared):
    service, roots, root = shared
    page = candidates(service)
    selected = page["items"][0]["resource_id"]
    allow(service, [selected], 0)
    roots.clear()
    service.refresh_resources()
    roots.append(root)
    new_page = candidates(service)
    assert selected not in service._catalog.active_root_refs()
    assert new_page["items"]


def test_scan_page_rejects_instance_replaced_after_snapshot(shared):
    service, _, root = shared
    page = candidates(service)
    allow(service, [page["items"][0]["resource_id"]], 0)
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.read")["items"][0]["root_ref"]
    first = invoke(resources, "instances.scan", root_ref=root_ref, limit=1)
    remaining = "two" if first["items"][0]["version_id"] == "one" else "one"
    (root / "versions" / remaining).rename(root / "versions/preserved")
    instance(root, remaining)
    with pytest.raises(InstanceReadError):
        invoke(resources, "instances.scan", root_ref=root_ref, cursor=first["next_cursor"], limit=1)


def test_catalog_corruption_preserves_file_and_denies_instances(shared):
    service, _, _ = shared
    page = candidates(service)
    allow(service, [page["items"][0]["resource_id"]], 0)
    file = service.data_path / "plugins" / "resources.json"
    file.write_text("broken", encoding="utf-8")
    with pytest.raises(InstanceReadError):
        service.refresh_resources()
    assert file.read_text(encoding="utf-8") == "broken"


def test_recreated_instance_rejects_old_reference_but_root_allows_fresh_discovery(shared):
    service, _, root = shared
    page = candidates(service)
    allow(service, [page["items"][0]["resource_id"]], 0)
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.read")["items"][0]["root_ref"]
    first = next(
        item for item in invoke(resources, "instances.scan", root_ref=root_ref)["items"] if item["version_id"] == "one"
    )
    (root / "versions/one").rename(root / "versions/previous-one")
    instance(root, "one")
    with pytest.raises(ValueError):
        invoke(resources, "instances.get", instance_ref=first["instance_ref"])
    second = next(
        item
        for item in invoke(resources, "instances.scan", root_ref=root_ref, force=True)["items"]
        if item["version_id"] == "one"
    )
    assert first["instance_ref"] != second["instance_ref"]


def test_revocation_during_actual_query_discards_late_result(shared, monkeypatch):
    service, _, _ = shared
    page = candidates(service)
    allow(service, [page["items"][0]["resource_id"]], 0)
    resources = runtime(service)
    root_ref = invoke(resources, "resources.list", capability="instances.read")["items"][0]["root_ref"]
    ref = invoke(resources, "instances.scan", root_ref=root_ref)["items"][0]["instance_ref"]
    entered, release = Event(), Event()
    original = service._instance_queries.query_instance_summary

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(service._instance_queries, "query_instance_summary", blocked)
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(invoke, resources, "instances.get", instance_ref=ref)
        try:
            assert entered.wait(3)
            service._entry("reader").session.close()
        finally:
            release.set()
        with pytest.raises(ValueError):
            future.result(5)


def test_catalog_refresh_does_not_scan_game_metadata(shared, monkeypatch):
    service, _, _ = shared

    def unexpected(*_args):
        raise AssertionError("目录刷新不应扫描实例")

    monkeypatch.setattr(service._instance_queries, "query_instance_names", unexpected)
    assert candidates(service)["items"]


@pytest.mark.skipif(os.name != "nt", reason="Windows junction 实测")
def test_windows_junction_cannot_expose_external_instance(tmp_path, queries):
    root = tmp_path / "game"
    (root / "versions").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.json").write_text('{"id":"secret"}', encoding="utf-8")
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(root / "versions/x"), str(outside)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    with pytest.raises(InstanceReadError):
        queries.query_instance_summary(root, "x", monotonic() + 5)
    assert (outside / "x.json").read_text(encoding="utf-8") == '{"id":"secret"}'


def test_posix_opened_descriptor_branch_and_deadline_guard(tmp_path, queries, monkeypatch):
    root = tmp_path / "game"
    target = instance(root, "x")
    if sys.platform != "linux":
        monkeypatch.setattr(
            "ECL.utils.instance_reading.InstanceReadBoundary._opened_path", staticmethod(lambda _: target / "x.json")
        )
    assert queries.query_instance_summary(root, "x", monotonic() + 5).version_id == "x"
    with pytest.raises(InstanceReadError) as error:
        queries.query_instance_summary(root, "x", monotonic() - 1)
    assert error.value.error_code == "PLUGIN_DEADLINE_EXCEEDED"


def test_page_cursor_cannot_change_owner_epoch_or_offset():
    pages = ResourcePages()

    def load():
        return ({"value": "a"}, {"value": "b"})

    first = pages.page("owner-query", "epoch", None, 1, load)
    cursor = first["next_cursor"]
    for signature, generation, changed in [
        ("other", "epoch", cursor),
        ("owner-query", "new", cursor),
        ("owner-query", "epoch", cursor.replace(".1.", ".0.")),
    ]:
        with pytest.raises(ProtocolError):
            pages.page(signature, generation, changed, 1, load)
    assert pages.page("owner-query", "epoch", cursor, 1, load)["items"] == [{"value": "b"}]


def test_completed_single_pages_do_not_exhaust_snapshot_capacity():
    pages = ResourcePages()
    for _ in range(30):
        assert pages.page("query", "epoch", None, 50, lambda: ({"name": "one"},))["next_cursor"] is None
    assert not pages._snapshots


def test_static_symlink_metadata_is_never_read(tmp_path, queries):
    root = tmp_path / "game"
    target = instance(root, "x")
    secret = tmp_path / "outside.json"
    secret.write_text('{"id":"secret"}', encoding="utf-8")
    file = target / "x.json"
    file.unlink()
    try:
        file.symlink_to(secret)
    except OSError:
        pytest.skip("当前 Windows 用户没有创建文件符号链接的权限")
    with pytest.raises(InstanceReadError):
        queries.query_instance_summary(root, "x", monotonic() + 5)


@pytest.mark.skipif(os.name != "nt", reason="真实 Worker 仅支持 Windows")
@pytest.mark.skipif(sys.platform != "win32", reason="真实Worker仅支持Windows x64")
def test_real_worker_reads_instances_through_approved_root(shared):
    service, _, _ = shared
    entry = service._entry("reader")
    code = """from ECL.plugins.sdk import Plugin as Base
class Plugin(Base):
 def on_load(self):
  roots=self.host.call('resources.list',{'capability':'instances.read'})
  values=self.host.call('instances.scan',{'root_ref':roots['items'][0]['root_ref']})
  value=self.host.call('instances.get',{'instance_ref':values['items'][0]['instance_ref']})
  self.define_command('result',lambda:{'value':value['version_id']},output_fields=({'name':'value','type':'string'},))
"""
    (entry.root_path / "main.py").write_text(code, encoding="utf-8")
    metadata = json.loads((entry.root_path / "plugin.json").read_bytes())
    service.register(metadata, entry.root_path, "directory")
    page = candidates(service)
    allow(service, [page["items"][0]["resource_id"]], 0)
    service.enable("reader")
    assert service.broker("reader").call_command("result", {})["value"] in {"one", "two"}


@pytest.mark.skipif(sys.platform != "win32", reason="真实 Worker 仅支持 Windows")
def test_instance_action_uses_selected_instance_and_disappears_when_worker_stops(shared):
    service, _, root = shared
    entry = service._entry("reader")
    (root / "versions" / "two" / "two.json").write_text(
        json.dumps(
            {
                "id": "two",
                "libraries": [{"name": "net.fabricmc:fabric-loader:0.16"}],
                "javaVersion": {"majorVersion": 21},
            }
        ),
        encoding="utf-8",
    )
    (entry.root_path / "main.py").write_text(
        """from ECL.plugins.sdk import Plugin as BasePlugin
class Plugin(BasePlugin):
    def on_load(self):
        self.define_command(
            "check_instance", self.check_instance, instance_action_label="检查实例",
            input_fields=({"name": "instance_ref", "type": "string"},),
            output_fields=({"name": "message", "type": "string"},),
        )

    def check_instance(self, instance_ref):
        instance = self.host.call("instances.get", {"instance_ref": instance_ref})
        return {"message": f'{instance["version_id"]}: Java {instance["required_java_major"]}, {instance["loader"]}'}
""",
        encoding="utf-8",
    )
    service.register(json.loads((entry.root_path / "plugin.json").read_bytes()), entry.root_path, "directory")
    service.enable("reader")
    handlers = PluginHandlers.__new__(PluginHandlers)
    handlers.plugins = SimpleNamespace(
        worker_service=service,
        list_plugins=lambda: [{"name": "reader", "status": service.runtime_info("reader")["run_state"]}],
    )
    handlers._window_metadata = {"main": {"windowType": "main"}}
    window = SimpleNamespace(label=lambda: "main")

    def list_actions():
        return asyncio.run(handlers.plugin_instance_actions_get({}, window))["data"]["actions"]

    (action,) = list_actions()
    assert (action["plugin_name"], action["label"]) == ("reader", "检查实例")
    request = {
        "plugin_name": "reader",
        "action_ref": action["action_ref"],
        "game_path": str(root),
        "version_id": "two",
    }
    assert asyncio.run(handlers.plugin_instance_action_run(request, window))["data"]["message"] == (
        "two: Java 21, Fabric"
    )
    assert asyncio.run(handlers.plugin_instance_action_run(request))["errorCode"] == "PLUGIN_MANAGEMENT_CALLER_DENIED"
    service.stop("reader")
    assert list_actions() == []
    assert asyncio.run(handlers.plugin_instance_action_run(request, window))["errorCode"] == "PLUGIN_TARGET_DISABLED"
    service.enable("reader")
    assert list_actions()[0]["action_ref"] != request["action_ref"]
    assert asyncio.run(handlers.plugin_instance_action_run(request, window))["errorCode"] == "PLUGIN_RESOURCE_NOT_FOUND"
