#!/usr/bin/env python3
import copy
import importlib.util
import io
from pathlib import Path
import tarfile
import unittest
from urllib.request import Request


spec = importlib.util.spec_from_file_location(
    "verify_pr", Path(__file__).resolve().parents[1] / "scripts/verify_pr.py"
)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)

ENTRY = {
    "name": "widget", "vers": "1.2.3", "kind": "lib", "repo": "owner/widget",
    "deps": {"std": "^0.5"}, "cksum": "a" * 64,
    "dl": "https://github.com/owner/widget/releases/download/v1.2.3/widget.tar.gz",
}
MANIFEST = b'[package]\nname = "widget"\nversion = "1.2.3"\nkind = "lib"\n' \
           b'[dependencies]\nstd = "^0.5"\n'


def check_archive(entry, contents):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tf:
        for filename, data in contents:
            member = tarfile.TarInfo(filename)
            member.size = len(data)
            tf.addfile(member, io.BytesIO(data))
    archive.seek(0)
    with tarfile.open(fileobj=archive, mode="r:gz") as tf:
        verify.verify_manifest(tf, entry)


class VerifyPackage(unittest.TestCase):
    def test_reject_ambiguous_shard_records(self):
        with self.assertRaisesRegex(RuntimeError, "Duplicate JSON key"):
            verify.parse_shard('{"yanked":true,"yanked":false}')
        with self.assertRaisesRegex(RuntimeError, "boolean"):
            verify.parse_shard('{"yanked":"false"}')

    def test_matching_release(self):
        self.assertEqual(verify.get_dist(ENTRY, "owner/widget"), (ENTRY["dl"], ENTRY["cksum"]))
        for filename in ("./asmr.toml", "widget-1.2.3/asmr.toml"):
            with self.subTest(filename=filename):
                check_archive(ENTRY, [(filename, MANIFEST)])

    def test_compiled_libraries_include_the_link_archive(self):
        contents = [("asmr.toml", MANIFEST), ("src/widget.s", b"ret\n")]
        with self.assertRaisesRegex(RuntimeError, r"requires .*lib/libwidget[.]a"):
            check_archive(ENTRY, contents)
        with self.assertRaisesRegex(RuntimeError, "standalone static archive"):
            check_archive(ENTRY, contents + [("lib/libwidget.a", b"!<thin>\nwidget.o")])
        check_archive(ENTRY, contents + [("./lib/libwidget.a", b"!<arch>\nwidget.o")])

    def test_wrong_release(self):
        for slug, tag in (("another/widget", "v1.2.3"), ("owner/widget", "v1.2.4")):
            bad = dict(ENTRY, dl=f"https://github.com/{slug}/releases/download/{tag}/widget.tar.gz")
            with self.subTest(bad=bad["dl"]), self.assertRaisesRegex(RuntimeError, "repository and version"):
                verify.get_dist(bad, "owner/widget")

        bad = dict(ENTRY, dist={"url": ENTRY["dl"], "sha256": "b" * 64})
        with self.assertRaisesRegex(RuntimeError, "Conflicting"):
            verify.get_dist(bad, "owner/widget")

    def test_manifest_identity_and_graph(self):
        for field, value in (("name", "other"), ("vers", "1.2.4"), ("kind", "bin"), ("deps", {})):
            bad = copy.deepcopy(ENTRY)
            bad[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "differs|differ"):
                check_archive(bad, [("asmr.toml", MANIFEST)])
        with self.assertRaisesRegex(RuntimeError, "one regular"):
            check_archive(ENTRY, [("asmr.toml", MANIFEST), ("widget/asmr.toml", MANIFEST)])

    def test_whole_release_can_add_link_dependencies(self):
        manifest = MANIFEST + b'[release.dependencies]\njit = "0.1.7"\n'
        entry = dict(ENTRY, deps={"std": "^0.5", "jit": "0.1.7"})
        check_archive(entry, [("asmr.toml", manifest)])
        with self.assertRaisesRegex(RuntimeError, "differ"):
            check_archive(ENTRY, [("asmr.toml", manifest)])
        repeated = manifest + b'std = "^0.5"\n'
        with self.assertRaisesRegex(RuntimeError, "distinct"):
            check_archive(entry, [("asmr.toml", repeated)])

    def test_foreign_redirect_and_missing_auth(self):
        redirect = verify.ReleaseRedirect()
        with self.assertRaisesRegex(RuntimeError, "outside"):
            redirect.redirect_request(Request(ENTRY["dl"]), None, 302, "", {}, "https://foreign.test/asset")
        with self.assertRaisesRegex(RuntimeError, "authenticated"):
            verify.verify_file("wi/dg/widget", None, [ENTRY], {}, "", "")


if __name__ == "__main__":
    unittest.main()
