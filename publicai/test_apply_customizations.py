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
    apply_non_int_status_code_fix,
    apply_slack_alerting_fix,
)


def _seed_minimal_upstream_tree(root: Path, *, streaming_shape: str, rust_router: bool = False) -> None:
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

    convert_path: Final = root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py"
    convert_path.parent.mkdir(parents=True, exist_ok=True)
    convert_path.write_text(
        """from typing import Final


def convert_to_model_response_object(response_object=None):
    if response_object is not None and "error" in response_object:
        error_obj = response_object["error"]
        has_meaningful_error = True
        if has_meaningful_error:
            error_args: Final = {"status_code": 422, "message": "Error in response object"}
            if isinstance(error_obj, dict):
                if "code" in error_obj:
                    error_args["status_code"] = error_obj["code"]
            return error_args
    return None
""",
        encoding="utf-8",
    )

    core_utils_path: Final = root / "litellm/utils.py"
    core_utils_path.parent.mkdir(parents=True, exist_ok=True)
    core_utils_path.write_text(
        '''from typing import Final


def should_retry(status_code: int) -> bool:
    """
    Retries on 408, 409, 429 and 500 errors.

    Any client error in the 400-499 range that isn't explicitly handled (such as 400 Bad Request, 401 Unauthorized, 403 Forbidden, 404 Not Found, etc.) would not trigger a retry.

    Reimplementation of openai's should retry logic, since that one can't be imported.
    https://github.com/openai/openai-python/blob/af67cfab4210d8e497c05390ce14f39105c77519/src/openai/_base_client.py#L639
    """
    # If the server explicitly says whether or not to retry, obey.
    # Retry on request timeouts.
    if status_code == 408:
        return True

    # Retry on lock timeouts.
    if status_code == 409:
        return True

    # Retry on rate limits.
    if status_code == 429:
        return True

    # Retry internal errors.
    if status_code >= 500:
        return True

    return False
''',
        encoding="utf-8",
    )

    router_path: Final = root / "litellm/router.py"
    router_path.parent.mkdir(parents=True, exist_ok=True)
    if rust_router:
        router_path.write_text("class Router:\n    pass\n", encoding="utf-8")
        rust_retries_path: Final = root / "litellm/router_rust/surface/retries.py"
        rust_retries_path.parent.mkdir(parents=True, exist_ok=True)
        rust_retries_path.write_text("class RustRetries:\n    pass\n", encoding="utf-8")
    else:
        router_path.write_text(
            """from typing import Final


class Router:
    def should_retry_this_error(self, error):
        status_code: Final = getattr(error, "status_code", None)
        if status_code is not None and not litellm.should_retry(status_code):
            # 401/403 are special cases - allow retry if multiple deployments exist (handled below)
            if status_code not in (401, 403):
                raise error
        return True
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
            self.assertTrue((root / "tests/unit/publicai/test_non_int_status_code_retry.py").is_file())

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

    def test_apply_non_int_status_code_fix_supports_rust_router_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="helper", rust_router=True)
            apply_all(root)
            convert_text: Final = (
                root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py"
            ).read_text(encoding="utf-8")
            utils_text: Final = (root / "litellm/utils.py").read_text(encoding="utf-8")
            apply_all(root)
            self.assertEqual(
                convert_text,
                (root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py").read_text(
                    encoding="utf-8"
                ),
            )
            self.assertEqual(utils_text, (root / "litellm/utils.py").read_text(encoding="utf-8"))
            self.assertIn("def _normalize_error_status_code(", convert_text)
            self.assertIn("def _coerce_retry_status_code(", utils_text)

    def test_apply_non_int_status_code_fix_fails_loudly_on_anchor_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="inline")
            (root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py").write_text(
                "def convert_to_model_response_object():\n    pass\n",
                encoding="utf-8",
            )
            with self.assertRaises(CustomizationError):
                apply_non_int_status_code_fix(root)

        with tempfile.TemporaryDirectory() as tmpdir:
            root2: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root2, streaming_shape="inline")
            (root2 / "litellm/utils.py").write_text("def should_retry(code):\n    return False\n", encoding="utf-8")
            with self.assertRaises(CustomizationError):
                apply_non_int_status_code_fix(root2)

        with tempfile.TemporaryDirectory() as tmpdir:
            root3: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root3, streaming_shape="inline")
            (root3 / "litellm/router.py").write_text("class Router:\n    pass\n", encoding="utf-8")
            with self.assertRaises(CustomizationError):
                apply_non_int_status_code_fix(root3)

    def test_generated_status_code_helpers_normalize_and_decide_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root: Final = Path(tmpdir)
            _seed_minimal_upstream_tree(root, streaming_shape="inline")
            apply_all(root)

            convert_path: Final = root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py"
            convert_ns: Final[dict[str, object]] = {}
            exec(compile(convert_path.read_text(encoding="utf-8"), str(convert_path), "exec"), convert_ns)
            normalize_code: Final = convert_ns["_normalize_error_status_code"]
            assert callable(normalize_code)
            self.assertEqual(normalize_code("capacity_exhausted"), 500)
            self.assertEqual(normalize_code("503"), 503)
            self.assertEqual(normalize_code("400"), 400)
            self.assertEqual(normalize_code(True), 500)
            self.assertEqual(normalize_code(10001), 500)

            utils_path: Final = root / "litellm/utils.py"
            utils_ns: Final[dict[str, object]] = {}
            exec(compile(utils_path.read_text(encoding="utf-8"), str(utils_path), "exec"), utils_ns)
            should_retry: Final = utils_ns["should_retry"]
            assert callable(should_retry)
            self.assertTrue(should_retry("capacity_exhausted"))
            self.assertTrue(should_retry("503"))
            self.assertTrue(should_retry(500))
            self.assertTrue(should_retry(429))
            self.assertFalse(should_retry("400"))
            self.assertFalse(should_retry(404))
            self.assertTrue(should_retry(True))


if __name__ == "__main__":
    unittest.main()
