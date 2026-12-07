import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_search_index
import verify_pr


TARGET = {"arch": ["wasm32"], "abi": ["none"], "os": ["none"], "assembler": ["wat"]}
ENTRY = {
    "name": "wat-demo", "vers": "1.0.0", "kind": "lib", "repo": "owner/wat-demo",
    "deps": {}, "target": TARGET,
}
PACKAGE = {
    "name": "wat-demo", "version": "1.0.0", "kind": "lib", "entry": "src/module.wat",
}


def manifest_bytes(package, target):
    lines = ["[package]"]
    lines.extend(f"{key} = {json.dumps(value)}" for key, value in package.items())
    if target is not None:
        lines.append("[target]")
        lines.extend(f"{key} = {json.dumps(value)}" for key, value in target.items())
    return ("\n".join(lines) + "\n").encode()


def check_archive(entry, package=PACKAGE, target=TARGET, files=None, prefix=""):
    if files is None:
        files = [("src/module.wat", b"(module)")]
    contents = [(prefix + "asmr.toml", manifest_bytes(package, target))]
    contents += [(prefix + name, value) for name, value in files]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, value in contents:
            if isinstance(value, tarfile.TarInfo):
                member = copy.copy(value)
                member.name = name
                archive.addfile(member)
            else:
                member = tarfile.TarInfo(name)
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
    buffer.seek(0)
    with tarfile.open(fileobj=buffer, mode="r:gz") as archive:
        verify_pr.verify_manifest(archive, entry)


class WatManifest(unittest.TestCase):
    def test_source_library_needs_no_precompiled_archive_or_wasm(self):
        for prefix in ("", "./", "wat-demo-1.0.0/"):
            with self.subTest(prefix=prefix):
                check_archive(ENTRY, prefix=prefix)
        check_archive(ENTRY, files=[("src/module.wat", b"(module)"),
                                    ("src/native.s", b"ret\n")])

    def test_package_scalars_and_registry_legacy_fields_are_normalized(self):
        fields = {key: values[0] for key, values in TARGET.items()}
        package = PACKAGE | fields
        check_archive(ENTRY, package=package, target=None)
        legacy = {key: value for key, value in ENTRY.items() if key != "target"} | fields
        check_archive(legacy, package=package, target=None)

    def test_target_table_takes_precedence(self):
        package = PACKAGE | {"arch": "x86_64", "assembler": "gas",
                             "os": "linux", "abi": "sysv"}
        check_archive(ENTRY, package=package)

    def test_wasip1_and_mixed_formats(self):
        wasi = TARGET | {"os": ["wasi"], "abi": ["wasip1"]}
        check_archive(ENTRY | {"target": wasi}, target=wasi)
        mixed = {"arch": ["x86_64", "wasm32"], "abi": ["sysv", "none"],
                 "os": ["linux", "none"], "assembler": ["gas", "wat"]}
        registry = {key: list(reversed(value)) for key, value in mixed.items()}
        check_archive(ENTRY | {"target": registry}, target=mixed)

    def test_registry_and_manifest_targets_must_match(self):
        for field, values in (("arch", ["x86_64"]), ("assembler", ["gas"]),
                              ("os", ["wasi"]), ("abi", ["wasip1"])):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "differs"):
                check_archive(ENTRY | {"target": TARGET | {field: values}})

    def test_explicit_complete_supported_targets_are_required(self):
        invalid = [
            (TARGET | {"arch": []}, "explicit"),
            (TARGET | {"arch": ["wasm32", "x86_64"]}, "WAT-only"),
            (TARGET | {"abi": ["sysv"]}, "none/none or wasi/wasip1"),
            (TARGET | {"os": ["wasi"]}, "none/none or wasi/wasip1"),
            (TARGET | {"assembler": ["gas"]}, "assembler wat"),
            (TARGET | {"arch": 32}, "string or an array"),
        ]
        for target, message in invalid:
            with self.subTest(target=target), self.assertRaisesRegex(RuntimeError, message):
                check_archive(ENTRY | {"target": target}, target=target)

    def test_publishing_requires_an_explicit_wat_entry(self):
        for package in ({key: value for key, value in PACKAGE.items() if key != "entry"},
                        PACKAGE | {"entry": "src/native.s"}):
            with self.subTest(package=package), self.assertRaisesRegex(RuntimeError, "explicit package.entry"):
                check_archive(ENTRY, package=package)

    def test_entry_is_a_relative_package_path(self):
        for source in ("/tmp/module.wat", "../module.wat", "src/../module.wat",
                       "src\\module.wat"):
            with self.subTest(source=source), self.assertRaisesRegex(RuntimeError, "relative path"):
                check_archive(ENTRY, package=PACKAGE | {"entry": source})

    def test_missing_duplicate_and_empty_entries_are_rejected(self):
        for files in ([], [("src/module.wat", b"")],
                      [("src/module.wat", b"(module)"), ("./src/module.wat", b"(module)")]):
            with self.subTest(files=files), self.assertRaisesRegex(RuntimeError, "one regular"):
                check_archive(ENTRY, files=files)

    def test_links_and_non_directory_parents_are_rejected(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE):
            member = tarfile.TarInfo()
            member.type = kind
            member.linkname = "elsewhere.wat"
            with self.subTest(kind=kind), self.assertRaisesRegex(RuntimeError, "one regular"):
                check_archive(ENTRY, files=[("src/module.wat", member)])
        parent = tarfile.TarInfo()
        parent.type = tarfile.SYMTYPE
        parent.linkname = "../elsewhere"
        with self.assertRaisesRegex(RuntimeError, "parent paths"):
            check_archive(ENTRY, files=[("src", parent), ("src/module.wat", b"(module)")])

    def test_native_packages_keep_existing_verification(self):
        native = {"name": "native", "vers": "1.0.0", "kind": "lib",
                  "target": {"arch": ["x86_64"]}, "deps": {}}
        package = {"name": "native", "version": "1.0.0", "kind": "lib"}
        check_archive(native, package=package, target=None, files=[])
        with self.assertRaisesRegex(RuntimeError, "lib/libnative[.]a"):
            check_archive(native, package=package, target=None, files=[("src/native.s", b"ret\n")])


class WatPackageSearch(unittest.TestCase):
    def test_wat_targets_survive_search_and_yanked_releases_disappear(self):
        wat = ENTRY | {"description": "WebAssembly module"}
        legacy = {key: value for key, value in wat.items() if key != "target"}
        legacy |= {"name": "wat-legacy"} | {key: value[0] for key, value in TARGET.items()}
        native = {"name": "native", "vers": "1.0.0", "repo": "owner/native",
                  "target": {"arch": ["x86_64"], "abi": ["sysv"],
                             "os": ["linux"], "assembler": ["gas"]}}
        withdrawn = wat | {"name": "withdrawn", "yanked": True}
        newer_yanked = wat | {"vers": "1.1.0", "yanked": True}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for entries in ([wat, newer_yanked], [legacy], [native], [withdrawn]):
                shard = root / verify_pr.shard_path(entries[0]["name"])
                shard.parent.mkdir(parents=True, exist_ok=True)
                shard.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
            with patch.object(build_search_index, "ROOT", root), contextlib.redirect_stdout(io.StringIO()):
                build_search_index.main()
            packages = {entry["name"]: entry for entry in json.loads((root / "search.json").read_text())["packages"]}
        self.assertEqual(set(packages), {"wat-demo", "wat-legacy", "native"})
        for name in ("wat-demo", "wat-legacy"):
            for field, values in TARGET.items():
                self.assertEqual(packages[name][field], values)
            self.assertEqual(packages[name]["versions"], ["1.0.0"])
            self.assertEqual(packages[name]["latest"], "1.0.0")
        self.assertEqual(packages["native"]["assembler"], ["gas"])


if __name__ == "__main__":
    unittest.main()
