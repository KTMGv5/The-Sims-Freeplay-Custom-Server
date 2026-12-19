"""Saved towns: keeping copies, switching between them and across game versions, cloning."""

from __future__ import annotations

import base64
import gzip
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cloudcell.save_compat import build_meta_db_b64
from sfp_server.cloudcell.towns import MAX_AUTO, MAX_NAMED
from sfp_server.config import ServerSettings
from sfp_server.storage import login_prehash
from tests.test_save_compat_and_tweaks import _build_minimal_v119_zbds_save


def _town(tag: str, *, old: bool = False) -> bytes:
    gz = gzip.compress(b"SBIN" + tag.encode(), mtime=0)
    return b"ZBIN" + gz if old else b"ZBDS" + (4 + len(tag)).to_bytes(4, "little") + gz


@pytest.fixture()
def app(tmp_path: Path):
    return create_app(ServerSettings(data_dir=tmp_path / "data", assets_dir=tmp_path / "assets",
                                     certs_dir=tmp_path / "certs", routing_mode="multi_domain"))


@pytest.fixture()
def c(app):
    with TestClient(app, client=("192.168.1.20", 5000)) as client:
        yield client


class Player:
    def __init__(self, c: TestClient, name: str) -> None:
        a = c.post("/private/register", json={"username": name, "password_prehash": login_prehash(name, "hunter22")}).json()["account"]
        self.c, self.mid, self.h = c, int(a["member_id"]), {"Authorization": f"Bearer {a['auth_token']}"}

    def put(self, raw: bytes, slot: str = "v119") -> None:
        md5 = base64.b64encode(hashlib.md5(raw).digest()).decode()
        meta = build_meta_db_b64(md5, "Phone", 1_700_000_000, game="ios" if slot == "ios" else "v119")
        assert self.c.put(f"/cloudsave/upload/{self.mid}/{slot}", content=raw, headers={"x-amz-meta-db": meta}).status_code == 200

    def cloud(self, slot: str = "v119") -> bytes:
        """What the game would download; checks that it would accept the metadata first."""
        url = f"/cloudsave/download/{self.mid}/{slot}"
        r = self.c.get(url)
        assert r.status_code == 200, r.text
        md5 = base64.b64encode(hashlib.md5(r.content).digest())
        assert md5 in base64.b64decode(self.c.head(url).headers["x-amz-meta-db"])
        return r.content

    def post(self, path: str, **body) -> dict:
        return self.c.post(f"/private/towns/{path}", json=body, headers=self.h).json()

    def list(self) -> dict:
        return self.c.get("/private/towns", headers=self.h).json()


def test_keep_switch_and_switch_back(c) -> None:
    p = Player(c, "alice")
    p.put(_town("one"))
    first = p.post("keep", name="  First\n town ")
    assert first["ok"] and [t["name"] for t in first["towns"]] == ["First town"]
    p.put(_town("two"))
    r = p.post("load", town_id=first["towns"][0]["id"])
    assert r["ok"] and r["current"][0]["waiting"]
    # the town that was replaced is kept on its own
    assert {(t["name"], t["auto"]) for t in r["towns"]} == {("First town", False), ("Before switching", True)}
    assert p.cloud() == _town("one")
    two = next(t["id"] for t in r["towns"] if t["auto"])
    assert p.post("load", town_id=two)["ok"] and p.cloud() == _town("two")


def test_upload_before_the_device_loaded_the_town_does_not_replace_it(c) -> None:
    p = Player(c, "alice")
    p.put(_town("one"))
    tid = p.post("keep", name="One")["towns"][0]["id"]
    p.put(_town("two"))
    p.post("load", town_id=tid)
    p.put(_town("two, played on"))  # the game's own upload
    assert "Uploaded while switching" in [t["name"] for t in p.list()["towns"]]
    assert p.cloud() == _town("one")
    # fetched: from here on the device's uploads count again
    assert not p.list()["current"][0]["waiting"]
    p.put(_town("one, played on"))
    assert p.cloud() == _town("one, played on")


def test_a_neighbors_visit_does_not_end_the_wait(c) -> None:
    p = Player(c, "alice")
    p.put(_town("one"))
    tid = p.post("keep", name="One")["towns"][0]["id"]
    p.put(_town("two"))
    p.post("load", town_id=tid)
    url = f"/cloudsave/download/{p.mid}/v119_visit"
    assert c.get(url).content == _town("one") and c.head(url).headers["x-amz-meta-db"]
    assert p.list()["current"][0]["waiting"]
    p.put(_town("two, played on"))
    assert p.cloud() == _town("one")


def test_old_town_is_offered_to_the_current_game_unchanged(c) -> None:
    p = Player(c, "alice")
    old = _town("ipad", old=True)
    p.put(old, "ios")
    r = p.post("load", from_slot="ios")
    assert r["ok"] and {(x["slot"], x["game"]) for x in r["current"]} == {("ios", "ios"), ("v119", "ios")}
    assert p.cloud() == old and p.cloud("ios") == old


def test_current_town_is_converted_for_the_old_game(c) -> None:
    p = Player(c, "alice")
    p.put(_build_minimal_v119_zbds_save())
    tid = p.post("keep", name="New")["towns"][0]["id"]
    assert p.post("load", town_id=tid, slot="ios")["ok"]
    assert p.cloud("ios").startswith(b"ZBIN")
    p.put(_town("broken"))
    bad = p.post("keep", name="Broken")["towns"][0]["id"]
    before = p.cloud("ios")
    r = p.post("load", town_id=bad, slot="ios")
    assert not r["ok"] and "converted" in r["message"] and p.cloud("ios") == before


def test_limits_keep_named_towns(c, tmp_path) -> None:
    p = Player(c, "alice")
    for i in range(MAX_NAMED):
        p.put(_town(f"n{i}"))
        assert p.post("keep", name=f"N{i}")["ok"]
    p.put(_town("extra"))
    assert not p.post("keep", name="Extra")["ok"]
    ids = [t["id"] for t in p.list()["towns"]]
    for i in range(MAX_AUTO + 3):
        p.put(_town(f"a{i}"))
        p.cloud()
        assert p.post("load", town_id=ids[i % 2])["ok"]
        p.cloud()
    towns = p.list()["towns"]
    assert sum(not t["auto"] for t in towns) == MAX_NAMED and sum(t["auto"] for t in towns) == MAX_AUTO
    assert len(list((tmp_path / "data" / "saves" / str(p.mid) / "towns").glob("*.sav"))) == len(towns)
    assert not p.post("rename", town_id=next(t["id"] for t in towns if t["auto"]), name="x")["ok"]
    assert p.post("delete", town_id=ids[0])["ok"]
    assert p.post("rename", town_id=next(t["id"] for t in towns if t["auto"]), name="x")["ok"]


def test_players_cannot_reach_each_others_towns(c) -> None:
    a, b = Player(c, "alice"), Player(c, "bob")
    a.put(_town("private"))
    tid = a.post("keep", name="Mine")["towns"][0]["id"]
    for path in ("load", "delete"):
        assert not b.post(path, town_id=tid)["ok"]
    assert not b.post("rename", town_id=tid, name="x")["ok"]
    assert b.list()["towns"] == [] and len(a.list()["towns"]) == 1
    assert c.get("/private/towns").status_code == 401
    assert c.post("/private/towns/load", json={"town_id": tid}).status_code == 401
    assert c.post("/private/towns/load", json={"town_id": tid, "slot": "../x"}, headers=a.h).status_code == 422


def test_clone_reaches_a_player_on_the_other_game_version(c) -> None:
    a, b, new = Player(c, "alice"), Player(c, "bob"), Player(c, "carol")
    old = _town("ipad", old=True)
    a.put(old, "ios")
    b.put(_town("bobs own"))
    sid = next(s["id"] for s in c.get("/admin/saves").json()["saves"] if s["member_id"] == a.mid)
    assert c.post(f"/admin/saves/{sid}/clone", json={"target_member_id": b.mid}).json()["slots"] == ["v119"]
    b.put(_town("bobs own, played on"))
    assert b.cloud() == old
    # own town, own town played on, and a copy of the clone that uploads can't replace
    assert sorted((t["game"], t["auto"]) for t in b.list()["towns"]) == [("ios", False), ("v119", True), ("v119", True)]
    assert "From alice" in [t["name"] for t in b.list()["towns"]]
    # nothing is known about this player's game yet
    assert c.post(f"/admin/saves/{sid}/clone", json={"target_member_id": new.mid}).json()["slots"] == ["ios", "v119"]
    assert new.cloud() == old == new.cloud("ios")
    # same player, other game
    assert c.post(f"/admin/saves/{sid}/clone", json={"target_member_id": a.mid, "target_slot_key": "v119"}).status_code == 200
    assert a.cloud() == old
    for body in ({"target_member_id": a.mid, "target_slot_key": "ios"}, {"target_member_id": b.mid, "target_slot_key": "../x"}):
        assert c.post(f"/admin/saves/{sid}/clone", json=body).status_code == 400


def test_edited_and_restored_saves_keep_metadata_the_game_accepts(c, monkeypatch) -> None:
    monkeypatch.setattr("sfp_server.admin.routes.patch_cloud_save", lambda raw, updates: (_town("edited"), {}))
    monkeypatch.setattr("sfp_server.admin.routes.inspect_cloud_save", lambda raw: {})
    p = Player(c, "alice")
    raw = _town("original")
    p.put(raw)
    sid = c.get("/admin/saves").json()["saves"][0]["id"]
    r = c.post(f"/admin/saves/{sid}/edit", json={"simoleons": 5}).json()
    assert p.cloud() == _town("edited")
    c.post(f"/admin/saves/{sid}/restore", json={"filename": r["backup_snapshot"]["filename"]})
    assert p.cloud() == raw


def test_deleting_a_save_still_works_while_a_switch_is_pending(c) -> None:
    p = Player(c, "alice")
    p.put(_town("one"))
    tid = p.post("keep", name="One")["towns"][0]["id"]
    p.post("load", town_id=tid)
    sid = c.get("/admin/saves").json()["saves"][0]["id"]
    assert c.delete(f"/admin/saves/{sid}").status_code == 200
    p.put(_town("fresh"))
    assert p.cloud() == _town("fresh")
