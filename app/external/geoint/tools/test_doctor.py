"""Unit tests for tools/doctor.py and tools/models.py (standard library only): `python3 -m unittest tools/test_doctor.py -v`."""
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doctor  # noqa: E402
import models  # noqa: E402


class FakeProc:
    def __init__(self, out="", rc=0): self.stdout, self.returncode, self.stderr = out, rc, ""


def ctx(env, tmp=None, run=None, fix=False):
    p = Path(tmp or tempfile.mkdtemp()) / ".env"
    p.write_text("x=1\n")
    p.chmod(0o600)
    return doctor.Ctx(env, p, fix=fix, run=run or (lambda *a, **k: FakeProc("", 1)))


class Helpers(unittest.TestCase):
    def test_parse_env_handles_quotes_comments_and_blank_lines(self):
        e = doctor.parse_env("# c\n\nA=1\nB='two words'\nC=\"x\"\nD=val # trailing\nE=\n")
        self.assertEqual(e, {"A": "1", "B": "two words", "C": "x", "D": "val", "E": ""})

    def test_weak_secret(self):
        self.assertIn("empty", doctor.weak_secret(""))
        self.assertIn("example", doctor.weak_secret("change-me"))
        self.assertIn("32", doctor.weak_secret("a1b2c3d4"))
        self.assertIn("different", doctor.weak_secret("a" * 40))
        self.assertIsNone(doctor.weak_secret("9f2c7e1b4a6d8035c1e9b7a2f4d6083b5e7c9a1d3f5b7092"))

    def test_overlapping_networks(self):
        self.assertEqual(doctor.overlapping({"a": "172.16.1.0/24", "b": "172.16.2.0/24"}), [])
        self.assertEqual(doctor.overlapping({"a": "172.16.0.0/16", "b": "172.16.2.0/24", "c": "10.0.0.0/8"}), [("a", "b")])
        self.assertEqual(doctor.overlapping({"a": "garbage", "b": "172.16.2.0/24"}), [])

    def test_port_free_sees_a_listener(self):
        s = socket.socket(); s.bind(("0.0.0.0", 0)); s.listen(1)
        try:
            self.assertFalse(doctor.port_free(s.getsockname()[1]))
        finally:
            s.close()

    def test_compose_version(self):
        self.assertEqual(doctor.compose_version("2.29.1\n"), (2, 29))
        self.assertEqual(doctor.compose_version("v2.20.0"), (2, 20))
        self.assertIsNone(doctor.compose_version("docker-compose version 1.x"[:0]))


class Checks(unittest.TestCase):
    def test_missing_env_file_blocks_with_the_fix(self):
        c = doctor.Ctx({}, Path("/nonexistent/.env"))
        r = list(doctor.check_env(c))
        self.assertEqual(r[0].level, doctor.FAIL); self.assertIn(".env.example", r[0].fix)

    def test_required_and_secret_checks(self):
        r = {x.name: x for x in doctor.check_env(ctx({"GEOINT_HOST": "h", "ACCESS_PEPPER": "short"}))}
        self.assertEqual(r["required settings"].level, doctor.FAIL); self.assertIn("GEOINT_WEIGHTS_HOST_PATH", r["required settings"].message)
        self.assertEqual(r["ACCESS_PEPPER"].level, doctor.FAIL)
        self.assertEqual(r["GEOINT_INGEST_TOKEN"].level, doctor.WARN)             # missing collector token only warns
        good = {k: "x" for k in doctor.REQUIRED} | {"GEOINT_HOST": "h", "ACCESS_PEPPER": "9f2c7e1b4a6d8035c1e9b7a2f4d6083b5e7c9a1d3f5b7092"}
        r2 = {x.name: x for x in doctor.check_env(ctx(good))}
        self.assertEqual(r2["required settings"].level, doctor.OK); self.assertEqual(r2["ACCESS_PEPPER"].level, doctor.OK)

    def test_the_public_address_comes_from_either_setting(self):
        base = {k: "x" for k in doctor.REQUIRED} | {"ACCESS_PEPPER": "9f2c7e1b4a6d8035c1e9b7a2f4d6083b5e7c9a1d3f5b7092"}
        self.assertEqual({x.name: x for x in doctor.check_env(ctx(base))}["required settings"].level, doctor.FAIL)
        for k in ("GEOINT_HOST", "FORTRESS_PUBLIC_BASE_URL"):
            self.assertEqual({x.name: x for x in doctor.check_env(ctx(base | {k: "v"}))}["required settings"].level, doctor.OK)

    def test_sso_needs_the_snsf_address_in_either_spelling(self):
        base = {k: "x" for k in doctor.REQUIRED} | {"GEOINT_HOST": "h", "ACCESS_PEPPER": "9f2c7e1b4a6d8035c1e9b7a2f4d6083b5e7c9a1d3f5b7092", "GEOINT_SSO_MODE": "production"}
        self.assertEqual({x.name: x for x in doctor.check_env(ctx(base))}["SNSF sign-in"].level, doctor.FAIL)
        for k in ("GEOINT_SSO_SNSF_URL", "GEOINT_SSO_SNSF_URLS"):
            self.assertEqual({x.name: x for x in doctor.check_env(ctx(base | {k: "http://s"}))}["SNSF sign-in"].level, doctor.OK)

    def test_access_off_and_bad_sso_mode_block(self):
        base = {k: "x" for k in doctor.REQUIRED} | {"GEOINT_HOST": "h", "ACCESS_PEPPER": "9f2c7e1b4a6d8035c1e9b7a2f4d6083b5e7c9a1d3f5b7092"}
        self.assertTrue(any(x.name == "access engine" and x.level == doctor.FAIL for x in doctor.check_env(ctx(base | {"GEOINT_ACCESS_MODE": "off"}))))
        self.assertTrue(any(x.name == "GEOINT_SSO_MODE" and x.level == doctor.FAIL for x in doctor.check_env(ctx(base | {"GEOINT_SSO_MODE": "maybe"}))))

    def test_an_empty_mount_is_a_blocking_problem_not_an_empty_geoint(self):
        with tempfile.TemporaryDirectory() as t:
            empty = Path(t) / "nas"; empty.mkdir()
            r = list(doctor.check_paths(ctx({"GEOINT_MOSAIC_MOUNT_HOST_PATH": str(empty)}, tmp=t)))
            self.assertTrue(any(x.level == doctor.FAIL and "not mounted" in x.message for x in r))
            (empty / "a").write_text("x")
            r = list(doctor.check_paths(ctx({"GEOINT_MOSAIC_MOUNT_HOST_PATH": str(empty)}, tmp=t)))
            self.assertTrue(any(x.name == "GEOINT_MOSAIC_MOUNT_HOST_PATH" and x.level == doctor.OK for x in r))

    def test_fix_creates_the_data_folders(self):
        with tempfile.TemporaryDirectory() as t:
            env = {k: str(Path(t) / k.lower()) for k in ("GEOINT_DB_HOST_PATH", "GEOINT_LOG_HOST_PATH", "GEOINT_BACKUP_HOST_PATH", "GEOINT_CONVERSION_ROOT_HOST_PATH",
                                                       "GEOINT_MOSAIC_CACHE_HOST_PATH", "GEOINT_CD_OUTPUT_DIR_HOST_PATH", "FORTRESS_CHANGE_OUTPUT_ROOT_HOST_PATH", "FORTRESS_BORDER_IMAGE_ROOT_HOST_PATH")}
            self.assertTrue(any(x.level == doctor.FAIL for x in doctor.check_paths(ctx(env, tmp=t))))
            r = list(doctor.check_paths(ctx(env, tmp=t, fix=True)))
            self.assertTrue(all(Path(v).is_dir() for v in env.values()) and any("created" in x.message for x in r))
            self.assertTrue(all(x.level != doctor.FAIL for x in doctor.check_paths(ctx(env, tmp=t))))

    def test_subnet_checks(self):
        r = list(doctor.check_networks(ctx({"GEOINT_SUBNET": "172.16.5.0/24", "GEOINT_INGEST_LINK_SUBNET": "172.16.5.0/25"})))
        self.assertTrue(any(x.level == doctor.FAIL and "overlap" in x.message for x in r))
        r = list(doctor.check_networks(ctx({"GEOINT_SUBNET": "nonsense"})))
        self.assertEqual(r[0].level, doctor.FAIL)

    def test_a_clash_with_another_docker_network_is_found(self):
        def run(cmd, **k):
            if cmd[:3] == ["docker", "network", "ls"] and "-q" in cmd: return FakeProc("abc\n")
            if cmd[:3] == ["docker", "network", "inspect"]: return FakeProc("other-net||172.16.254.0/24 \n")
            return FakeProc("", 1)
        r = list(doctor.check_networks(ctx({}, run=run)))
        self.assertTrue(any(x.level == doctor.FAIL and "other-net" in x.message for x in r))

    def test_foreign_network_names_are_refused(self):
        def run(cmd, **k):
            if cmd[:3] == ["docker", "network", "ls"] and "--format" in cmd: return FakeProc("geoint-net|someone_else\n")
            return FakeProc("", 1)
        r = list(doctor.check_networks(ctx({}, run=run)))
        self.assertTrue(any(x.name == "network names" and x.level == doctor.FAIL for x in r))

    def test_missing_yukta_source_blocks_a_first_build(self):
        def run(cmd, **k): return FakeProc("", 1)                     # image inspect fails: not built
        r = list(doctor.check_build_inputs(ctx({}, run=run)))
        self.assertEqual(r[0].level, doctor.FAIL); self.assertIn("YUKTA_SRC_DIR", r[0].fix)
        self.assertEqual(list(doctor.check_build_inputs(ctx({"GITHUB_TOKEN": "t"}, run=run)))[0].level, doctor.OK)

    def test_a_broken_check_is_reported_not_fatal(self):
        def boom(c): raise RuntimeError("x")
        saved = doctor.CHECKS
        doctor.CHECKS = (boom, doctor.check_docker)
        try:
            out = doctor.run_all(ctx({}))
        finally:
            doctor.CHECKS = saved
        self.assertEqual(out[0].level, doctor.WARN)


class Models(unittest.TestCase):
    def test_manifest_verify_roundtrip_and_damage_detection(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "mccanet").mkdir(); (d / "mccanet" / "best_model.pt").write_bytes(b"A" * 100)
            (d / "bit").mkdir(); (d / "bit" / "best_model.pt").write_bytes(b"B" * 50)
            m = models.build_manifest(d)
            (d / "MANIFEST.json").write_text(json.dumps(m))
            by = {x["name"]: x for x in m["models"]}
            self.assertTrue(by["mccanet"]["required"]); self.assertFalse(by["bit"]["required"])
            self.assertTrue(models.verify(d)["ok"])
            (d / "bit" / "best_model.pt").write_bytes(b"C" * 50)                    # same size, different content: only the checksum sees it
            self.assertTrue(models.verify(d, quick=True)["ok"])
            rep = models.verify(d)
            self.assertTrue(rep["ok"])                                               # optional model damaged: reported, not blocking
            self.assertIn("checksum", [x for x in rep["models"] if x["name"] == "bit"][0]["status"])
            (d / "mccanet" / "best_model.pt").write_bytes(b"A" * 99)
            self.assertFalse(models.verify(d, quick=True)["ok"])
            (d / "mccanet" / "best_model.pt").unlink()
            self.assertIn("missing", [x for x in models.verify(d)["models"] if x["name"] == "mccanet"][0]["status"])

    def test_regenerating_keeps_hand_edited_roles(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t); (d / "x").mkdir(); (d / "x" / "m.onnx").write_bytes(b"1")
            first = models.build_manifest(d); first["models"][0]["required"] = True; first["models"][0]["role"] = "mine"
            again = models.build_manifest(d, first)
            self.assertEqual((again["models"][0]["required"], again["models"][0]["role"]), (True, "mine"))

    def test_no_manifest_is_reported(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertFalse(models.verify(Path(t))["ok"])


if __name__ == "__main__":
    unittest.main()
