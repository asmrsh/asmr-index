import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_symbol_search import PAGE_LIMIT, compact_json, write_pages


class SymbolPages(unittest.TestCase):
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
            write_pages(root, query, iter(rows), kind="macro")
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
