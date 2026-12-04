import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_symbol_search import (
    PAGE_LIMIT, PRESENCE_LIMIT, PRESENCE_SHARDED, build, compact_json, write_artifacts, write_json, write_pages,
)


class SymbolPages(unittest.TestCase):
    def test_large_fingerprint_index_emits_bounded_shards_and_drops_saturated_shards(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = Mock()
            count = PRESENCE_LIMIT // 2 + 1
            keys = [f"{i % 16:x}" + hashlib.sha256(str(i).encode()).hexdigest()[1:] for i in range(count)]

            def populate(values):
                rows = [("code", sha, "demo", "api", "1.0.0", "function", None) for sha in sorted(values)]
                db.execute.side_effect = [[("code", len(values))], iter(rows)]
                write_artifacts(root, db)

            with patch("build_symbol_search.write_result_pages"):
                populate(keys)
                presence = root / "code/presence-v1.bin"
                self.assertEqual(presence.read_bytes(), PRESENCE_SHARDED + b"\x01")
                shards = {p.stem: p.read_bytes()[32:] for p in (root / "code/presence-shards-v1").glob("*.bin")}
                self.assertEqual(len(shards), 16)
                for sha in keys:
                    bits = shards[sha[0]]
                    self.assertLessEqual(len(bits), PRESENCE_LIMIT)
                    for i in range(1, 17, 4):
                        bit = int(sha[i:i + 4], 16) & (len(bits) * 8 - 1)
                        self.assertTrue(bits[bit >> 3] & (1 << (bit & 7)))
                populate([f"{i:064x}" for i in range(count)])
                self.assertFalse((root / "code/presence-shards-v1/0.bin").exists())
            self.assertEqual(json.loads((root / "code/index.json").read_bytes()), {"schema": 1})

    def test_code_search_record_is_bound_to_the_release_artifact(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact, code = "a" * 64, "b" * 64
            metadata = compact_json({"kind": "function", "files": [{"kind": "o", "sha256": artifact}],
                                     "declared_contract": "in: rdi | clobber: rax | ret: rax"})
            pointer = hashlib.sha256(metadata.encode()).hexdigest()
            record = root / "packages/demo/1.0.0" / f"{pointer}.json"
            record.parent.mkdir(parents=True)
            record.write_text(metadata)
            write_json(root / "symbols/00/demo_fn.json", {"demo": {"1.0.0": pointer}})
            supplemental = root / "code-records/demo/1.0.0" / f"{pointer}.json"
            write_json(supplemental, {"artifact_sha256": artifact, "code_sha256": code})
            build(root)
            self.assertEqual(json.loads((root / "code" / code[:2] / code / "1.json").read_bytes()), {
                "results": [{"export": "demo::demo_fn", "version": "1.0.0", "kind": "function",
                             "declared_contract": "in: rdi | clobber: rax | ret: rax"}],
                "next_page": None,
            })
            self.assertEqual(record.read_text(), metadata)
            write_json(supplemental, {"artifact_sha256": "c" * 64, "code_sha256": code})
            with self.assertRaisesRegex(ValueError, "function search record differs"):
                build(root)

    def test_macro_search_record_indexes_exact_and_positional_patterns(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact, exact, positional = "a" * 64, "b" * 64, "c" * 64
            metadata = compact_json({"kind": "macro", "files": [{"kind": "inc", "sha256": artifact}],
                                     "signature": "demo_write fd", "requires": []})
            pointer = hashlib.sha256(metadata.encode()).hexdigest()
            record = root / "packages/demo/1.0.0" / f"{pointer}.json"
            record.parent.mkdir(parents=True)
            record.write_text(metadata)
            write_json(root / "symbols/00/demo_write.json", {"demo": {"1.0.0": pointer}})
            supplemental = root / "macro-records/demo/1.0.0" / f"{pointer}.json"
            write_json(supplemental, {"artifact_sha256": artifact, "macro_sha256": exact,
                                      "macro_params_sha256": positional})
            build(root)
            for directory, sha in (("macros", exact), ("macro-params", positional)):
                page = json.loads((root / directory / sha[:2] / sha / "1.json").read_bytes())
                self.assertEqual(page["results"], [
                    {"export": "demo::demo_write", "version": "1.0.0", "kind": "macro",
                     "signature": "demo_write fd"},
                ])
            self.assertEqual(record.read_text(), metadata)
            write_json(supplemental, {"artifact_sha256": artifact, "code_sha256": exact})
            with self.assertRaisesRegex(ValueError, "invalid macro search record"):
                build(root)

    def test_dense_macro_pages_keep_every_projected_contract(self):
        query = "wide"
        package = "p" * 250
        contract = {"signature": "macro " + "x" * 344,
                    "declared_contract": "in: " + "rdi, " * 64 + "rsi | clobber: rax | ret: rax"}
        symbols = [f"wide{'s' * 230}{index:02}" for index in range(40)]
        rows = [(query, symbol, package, "1.0.0", "macro", compact_json(contract))
                for symbol in symbols]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_pages(root, query, iter(rows))
            key = hashlib.sha256(query.encode()).hexdigest()
            bucket = root / "search" / "kinds" / "macro" / key[:2] / key
            page = 1
            results = []
            while page is not None:
                raw = (bucket / f"{page}.json").read_bytes()
                self.assertLessEqual(len(raw), PAGE_LIMIT)
                data = json.loads(raw)
                self.assertLess(len(data["results"]), 32)
                results.extend(data["results"])
                self.assertIn(data["next_page"], (None, page + 1))
                page = data["next_page"]
            self.assertEqual(results, [
                {"export": f"{package}::{symbol}", "version": "1.0.0", "kind": "macro", **contract}
                for symbol in symbols
            ])
