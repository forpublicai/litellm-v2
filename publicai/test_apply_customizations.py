from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from typing import Final

from publicai.apply_customizations import (
    CustomizationError,
    apply_all,
    apply_mistral_fix,
    apply_multiple_request_ids,
    apply_slack_alerting_fix,
)


def _seed_minimal_upstream_tree(root: Path, *, streaming_shape: str) -> None:
    spend_path: Final = root / "litellm/proxy/spend_tracking/spend_management_endpoints.py"
    spend_path.parent.mkdir(parents=True, exist_ok=True)
    spend_path.write_text(
        """from typing import Final


async def ui_view_spend_logs(
    request_id: str | None = fastapi.Query(
        default=None,
        description="request_id to get spend logs for specific request_id",
    ),
):
    where_conditions = {}
    if True:
        if request_id is not None:
            where_conditions["request_id"] = request_id
        request_id_filter: Final = where_conditions.get("request_id")
        sql_conditions = []
        sql_params = []
        p = 1
        if isinstance(request_id_filter, str):
            sql_conditions.append(f"(request_id = ${p} OR litellm_call_id = ${p})")
            sql_params.append(request_id_filter)
            p += 1
""",
        encoding="utf-8",
    )

    mistral_path: Final = root / "litellm/llms/mistral/chat/transformation.py"
    mistral_path.parent.mkdir(parents=True, exist_ok=True)
    mistral_path.write_text(
        """class MistralChatResponseIterator:
    def chunk_parser(self, chunk: dict):
        try:
            for choice in chunk.get("choices", []):
                delta = choice.get("delta", {})
                content = delta.get("content")
                if isinstance(content, list):
                    (
                        normalized_text,
                        thinking_blocks,
                        reasoning_content,
                    ) = self._normalize_content_blocks(content)
                    delta["content"] = normalized_text
        except Exception:
            return chunk
""",
        encoding="utf-8",
    )

    streaming_body: Final = (
        """class CustomStreamWrapper:
    def is_chunk_non_empty(self, completion_obj):
        if (
            "content" in completion_obj
            and (isinstance(completion_obj["content"], str) and len(completion_obj["content"]) > 0)
        ):
            return True
        return False

    def step(self, choice):
        self.response_uptil_now += choice.delta.get("content", "") or ""
"""
        if streaming_shape == "inline"
        else """class CustomStreamWrapper:
    def is_chunk_non_empty(self, completion_obj):
        if (
            "content" in completion_obj
            and (isinstance(completion_obj["content"], str) and len(completion_obj["content"]) > 0)
        ):
            return True
        return False

    def _accumulate_streamed_delta(self, delta: object) -> None:
        content = delta.get("content")
        self.response_uptil_now += content if isinstance(content, str) else ""
"""
    )
    streaming_path: Final = root / "litellm/litellm_core_utils/streaming_handler.py"
    streaming_path.parent.mkdir(parents=True, exist_ok=True)
    streaming_path.write_text(f"\n{streaming_body}", encoding="utf-8")

    utils_path: Final = root / "litellm/proxy/utils.py"
    utils_path.parent.mkdir(parents=True, exist_ok=True)
    utils_path.write_text(
        """def _is_client_error_exception(exc: Exception) -> bool:
    return False


class ProxyLogging:
    async def post_call_failure_hook(self, original_exception: Exception, error_type=None):
        if AlertType.llm_exceptions in self.alert_types and not _is_client_error_exception(original_exception):
            pass
""",
        encoding="utf-8",
    )


class TestApplyCustomizations(unittest.TestCase):
    def test_apply_all_supports_inline_shape_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="inline")
            apply_all(root)
            first_pass_streaming: Final = (root / "litellm/litellm_core_utils/streaming_handler.py").read_text(
                encoding="utf-8"
            )
            apply_all(root)
            second_pass_streaming: Final = (root / "litellm/litellm_core_utils/streaming_handler.py").read_text(
                encoding="utf-8"
            )
            self.assertEqual(first_pass_streaming, second_pass_streaming)
            self.assertIn("_publicai_extract_delta_text", second_pass_streaming)
            self.assertTrue((root / "litellm/proxy/publicai_client_error_filter.py").is_file())
            self.assertTrue((root / "tests/unit/publicai/test_multiple_request_ids.py").is_file())
            self.assertTrue((root / "tests/unit/publicai/test_mistral_list_content_streaming.py").is_file())
            self.assertTrue((root / "tests/unit/publicai/test_slack_exception_alerting.py").is_file())

    def test_apply_all_supports_helper_shape_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="helper")
            apply_all(root)
            first_pass_streaming: Final = (root / "litellm/litellm_core_utils/streaming_handler.py").read_text(
                encoding="utf-8"
            )
            apply_all(root)
            second_pass_streaming: Final = (root / "litellm/litellm_core_utils/streaming_handler.py").read_text(
                encoding="utf-8"
            )
            self.assertEqual(first_pass_streaming, second_pass_streaming)
            self.assertIn(
                "self.response_uptil_now += _publicai_extract_delta_text(content)",
                second_pass_streaming,
            )

    def test_apply_all_supports_both_streaming_shapes_simultaneously(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="inline")
            streaming_path: Final = root / "litellm/litellm_core_utils/streaming_handler.py"
            streaming_path.write_text(
                streaming_path.read_text(encoding="utf-8")
                + "\n    def _accumulate_streamed_delta(self, delta: object) -> None:\n"
                + '        content = delta.get("content")\n'
                + '        self.response_uptil_now += content if isinstance(content, str) else ""\n',
                encoding="utf-8",
            )
            apply_all(root)
            first_pass: Final = streaming_path.read_text(encoding="utf-8")
            self.assertNotIn('self.response_uptil_now += choice.delta.get("content", "") or ""', first_pass)
            self.assertNotIn('self.response_uptil_now += content if isinstance(content, str) else ""', first_pass)
            self.assertIn(
                'self.response_uptil_now += _publicai_extract_delta_text(choice.delta.get("content", "") or "")',
                first_pass,
            )
            self.assertIn("self.response_uptil_now += _publicai_extract_delta_text(content)", first_pass)
            apply_all(root)
            self.assertEqual(first_pass, streaming_path.read_text(encoding="utf-8"))

    def test_apply_mistral_fix_completes_partially_patched_streaming_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="inline")
            apply_mistral_fix(root)
            streaming_path: Final = root / "litellm/litellm_core_utils/streaming_handler.py"
            streaming_path.write_text(
                streaming_path.read_text(encoding="utf-8")
                + "\n    def _accumulate_streamed_delta(self, delta: object) -> None:\n"
                + '        content = delta.get("content")\n'
                + '        self.response_uptil_now += content if isinstance(content, str) else ""\n',
                encoding="utf-8",
            )
            apply_mistral_fix(root)
            patched_helper: Final = streaming_path.read_text(encoding="utf-8")
            self.assertNotIn('self.response_uptil_now += content if isinstance(content, str) else ""', patched_helper)
            self.assertIn("self.response_uptil_now += _publicai_extract_delta_text(content)", patched_helper)

        with tempfile.TemporaryDirectory() as tmpdir:
            root2: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root2, streaming_shape="helper")
            apply_mistral_fix(root2)
            streaming_path2: Final = root2 / "litellm/litellm_core_utils/streaming_handler.py"
            streaming_path2.write_text(
                streaming_path2.read_text(encoding="utf-8")
                + "\n    def step(self, choice):\n"
                + '        self.response_uptil_now += choice.delta.get("content", "") or ""\n',
                encoding="utf-8",
            )
            apply_mistral_fix(root2)
            patched_inline: Final = streaming_path2.read_text(encoding="utf-8")
            self.assertNotIn('self.response_uptil_now += choice.delta.get("content", "") or ""', patched_inline)
            self.assertIn(
                'self.response_uptil_now += _publicai_extract_delta_text(choice.delta.get("content", "") or "")',
                patched_inline,
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            root3: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root3, streaming_shape="inline")
            streaming_path3: Final = root3 / "litellm/litellm_core_utils/streaming_handler.py"
            streaming_path3.write_text(
                streaming_path3.read_text(encoding="utf-8").replace(
                    'self.response_uptil_now += choice.delta.get("content", "") or ""',
                    "self.response_uptil_now = ''",
                ),
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_mistral_fix(root3)

    def test_missing_anchor_fails_loudly_across_all_customizations(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mistral_root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(mistral_root, streaming_shape="inline")
            (mistral_root / "litellm/llms/mistral/chat/transformation.py").write_text(
                "class MistralChatResponseIterator:\n    pass\n",
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_mistral_fix(mistral_root)

        with tempfile.TemporaryDirectory() as tmpdir:
            streaming_root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(streaming_root, streaming_shape="inline")
            (streaming_root / "litellm/litellm_core_utils/streaming_handler.py").write_text(
                "\nclass CustomStreamWrapper:\n    pass\n",
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_mistral_fix(streaming_root)

        with tempfile.TemporaryDirectory() as tmpdir:
            spend_root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(spend_root, streaming_shape="inline")
            (spend_root / "litellm/proxy/spend_tracking/spend_management_endpoints.py").write_text(
                "async def ui_view_spend_logs():\n    pass\n",
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_multiple_request_ids(spend_root)

        with tempfile.TemporaryDirectory() as tmpdir:
            utils_root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(utils_root, streaming_shape="inline")
            (utils_root / "litellm/proxy/utils.py").write_text(
                "def _is_client_error_exception(exc: Exception) -> bool:\n    return False\n",
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_slack_alerting_fix(utils_root)

    def test_generated_streaming_helpers_extract_text_and_detect_non_empty_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="helper")
            apply_all(root)
            patched_path: Final = root / "litellm/litellm_core_utils/streaming_handler.py"
            source: Final = patched_path.read_text(encoding="utf-8")
            tree: Final = ast.parse(source, filename=str(patched_path))
            helper_defs: Final[list[ast.stmt]] = [
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name in ("_publicai_is_non_empty_chunk_content", "_publicai_extract_delta_text")
            ]
            self.assertEqual(len(helper_defs), 2)
            namespace: Final[dict[str, object]] = {}
            exec(compile(ast.Module(body=helper_defs, type_ignores=[]), str(patched_path), "exec"), namespace)
            is_non_empty: Final = namespace["_publicai_is_non_empty_chunk_content"]
            extract_text: Final = namespace["_publicai_extract_delta_text"]
            assert callable(is_non_empty)
            assert callable(extract_text)

            self.assertTrue(is_non_empty("hello"))
            self.assertFalse(is_non_empty(""))
            self.assertTrue(is_non_empty([{"type": "reference", "url": "https://example.com"}]))
            self.assertFalse(is_non_empty([]))
            self.assertFalse(is_non_empty(None))

            self.assertEqual(extract_text("plain"), "plain")
            self.assertEqual(
                extract_text(
                    [
                        {"type": "text", "text": "Paris "},
                        {"type": "reference", "url": "https://example.com"},
                        {"type": "text", "text": None},
                        {"type": "text", "text": "rocks"},
                    ]
                ),
                "Paris rocks",
            )
            self.assertEqual(extract_text(None), "")


if __name__ == "__main__":
    unittest.main()
