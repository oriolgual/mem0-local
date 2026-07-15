import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "ollama" / "patch_mem0_ollama_embedder.py"
SPEC = importlib.util.spec_from_file_location("patch_mem0_ollama_embedder", SCRIPT)
patcher = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(patcher)


class EmbeddingPatchTest(unittest.TestCase):
    def helper(self):
        namespace = {"os": os}
        exec(patcher.HELPERS, namespace)
        return namespace["_embedding_prefix"]

    def test_patch_adds_action_aware_prefixes(self):
        source = '''import subprocess
import sys


class OllamaEmbedding:
    def embed(self, text, memory_action=None):
        response = self.client.embed(model=self.config.model, input=text)
        return response
'''

        patched, changed = patcher.patch_source(source)

        self.assertTrue(changed)
        self.assertIn(patcher.MARKER, patched)
        self.assertIn('"mxbai-embed-large"', patched)
        self.assertIn('"qwen3-embedding"', patched)
        self.assertIn("prefix = _embedding_prefix(self.config.model, memory_action)", patched)

    def test_patch_is_idempotent(self):
        source = '''import subprocess


class OllamaEmbedding:
    def embed(self, text, memory_action=None):
        response = self.client.embed(model=self.config.model, input=text)
'''
        first, first_changed = patcher.patch_source(source)
        second, second_changed = patcher.patch_source(first)

        self.assertTrue(first_changed)
        self.assertFalse(second_changed)
        self.assertEqual(first, second)

    def test_model_defaults_are_action_aware(self):
        prefix = self.helper()

        self.assertEqual(
            prefix("mxbai-embed-large:latest", "search"),
            "Represent this sentence for searching relevant passages: ",
        )
        self.assertTrue(prefix("qwen3-embedding:0.6b", "search").startswith("Instruct:"))
        self.assertEqual(prefix("mxbai-embed-large", "add"), "")
        self.assertEqual(prefix("bge-m3", "search"), "")

    def test_empty_environment_override_disables_a_default_prefix(self):
        prefix = self.helper()

        with patch.dict(os.environ, {"MEM0_EMBEDDER_SEARCH_PREFIX": ""}):
            self.assertEqual(prefix("mxbai-embed-large", "search"), "")


if __name__ == "__main__":
    unittest.main()
