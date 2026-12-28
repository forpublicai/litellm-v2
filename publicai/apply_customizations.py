from __future__ import annotations

import argparse
import ast
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

PUBLICAI_DIR: Final = Path(__file__).resolve().parent
OVERLAY_DIR: Final = PUBLICAI_DIR / "overlay"
TESTS_DIR: Final = PUBLICAI_DIR / "tests"


class CustomizationError(RuntimeError):
    pass


def _replace_exact(
    content: str,
    old: str,
    new: str,
    *,
    label: str,
    expected_count: int | None = 1,
) -> str:
    if new in content:
        return content
    matches: Final = content.count(old)
    if matches == 0:
        raise CustomizationError(f"Anchor not found for {label}")
    if expected_count is not None and matches != expected_count:
        raise CustomizationError(f"Expected {expected_count} match(es) for {label}, found {matches}")
    return content.replace(old, new)


def _write_validated_python(path: Path, content: str) -> None:
    try:
        ast.parse(content, filename=str(path))
    except SyntaxError as exc:
        raise CustomizationError(f"Patched file {path} failed syntax validation: {exc}") from exc
    path.write_text(content, encoding="utf-8")


def apply_multiple_request_ids(repo_root: Path) -> None:
    target: Final = repo_root / "litellm/proxy/spend_tracking/spend_management_endpoints.py"
    if not target.is_file():
        raise CustomizationError(f"Missing target file: {target}")

    original: Final = target.read_text(encoding="utf-8")

    after_param: Final = _replace_exact(
        original,
        old=(
            "    request_id: str | None = fastapi.Query(\n"
            "        default=None,\n"
            '        description="request_id to get spend logs for specific request_id",\n'
            "    ),\n"
        ),
        new=(
            "    request_id: str | None = fastapi.Query(\n"
            "        default=None,\n"
            '        description="request_id to get spend logs for specific request_id",\n'
            "    ),\n"
            "    request_ids: str | None = fastapi.Query(\n"
            "        default=None,\n"
            '        description="Comma-separated request IDs (max 10000) to filter logs",\n'
            "    ),\n"
        ),
        label="spend_management_endpoints.py request_ids query parameter",
    )

    after_where: Final = _replace_exact(
        after_param,
        old=('        if request_id is not None:\n            where_conditions["request_id"] = request_id\n'),
        new=(
            "        if request_id is not None:\n"
            '            where_conditions["request_id"] = request_id\n'
            "        elif request_ids is not None:\n"
            '            id_list: Final = [rid.strip() for rid in request_ids.split(",") if rid.strip()][:10000]\n'
            "            if id_list:\n"
            '                where_conditions["request_id"] = {"in": id_list}\n'
        ),
        label="spend_management_endpoints.py request_ids where_conditions",
    )

    after_sql: Final = _replace_exact(
        after_where,
        old=(
            "        if isinstance(request_id_filter, str):\n"
            '            sql_conditions.append(f"(request_id = ${p} OR litellm_call_id = ${p})")\n'
            "            sql_params.append(request_id_filter)\n"
            "            p += 1\n"
        ),
        new=(
            "        if isinstance(request_id_filter, str):\n"
            '            sql_conditions.append(f"(request_id = ${p} OR litellm_call_id = ${p})")\n'
            "            sql_params.append(request_id_filter)\n"
            "            p += 1\n"
            '        elif isinstance(request_id_filter, dict) and "in" in request_id_filter:\n'
            '            sql_conditions.append(f"request_id = ANY(${p}::text[])")\n'
            '            sql_params.append(request_id_filter["in"])\n'
            "            p += 1\n"
        ),
        label="spend_management_endpoints.py request_ids SQL filter",
    )

    _write_validated_python(target, after_sql)


def apply_mistral_fix(repo_root: Path) -> None:
    mistral_target: Final = repo_root / "litellm/llms/mistral/chat/transformation.py"
    if not mistral_target.is_file():
        raise CustomizationError(f"Missing target file: {mistral_target}")

    mistral_original: Final = mistral_target.read_text(encoding="utf-8")
    mistral_patched: Final = _replace_exact(
        mistral_original,
        old=(
            "                if isinstance(content, list):\n"
            "                    (\n"
            "                        normalized_text,\n"
            "                        thinking_blocks,\n"
            "                        reasoning_content,\n"
            "                    ) = self._normalize_content_blocks(content)\n"
            '                    delta["content"] = normalized_text\n'
        ),
        new=(
            "                if isinstance(content, list):\n"
            "                    has_references = any(\n"
            '                        isinstance(b, dict) and b.get("type") not in ("thinking", "text")\n'
            "                        for b in content\n"
            "                    )\n"
            "                    (\n"
            "                        normalized_text,\n"
            "                        thinking_blocks,\n"
            "                        reasoning_content,\n"
            "                    ) = self._normalize_content_blocks(content)\n"
            "                    if not has_references:\n"
            '                        delta["content"] = normalized_text\n'
        ),
        label="mistral/chat/transformation.py reference block preservation",
    )
    _write_validated_python(mistral_target, mistral_patched)

    streaming_target: Final = repo_root / "litellm/litellm_core_utils/streaming_handler.py"
    if not streaming_target.is_file():
        raise CustomizationError(f"Missing target file: {streaming_target}")

    streaming_original: Final = streaming_target.read_text(encoding="utf-8")
    helper_def: Final = (
        "\n"
        "def _publicai_is_non_empty_chunk_content(content: object) -> bool:\n"
        "    if isinstance(content, str):\n"
        "        return len(content) > 0\n"
        "    if isinstance(content, list):\n"
        "        return bool(content)\n"
        "    return False\n"
        "\n\n"
        "def _publicai_extract_delta_text(delta_content: object) -> str:\n"
        "    if isinstance(delta_content, str):\n"
        "        return delta_content\n"
        "    if isinstance(delta_content, list):\n"
        '        return "".join(\n'
        '            str(item.get("text") or "") if isinstance(item, dict) else str(item)\n'
        "            for item in delta_content\n"
        '            if not isinstance(item, dict) or item.get("type") == "text"\n'
        "        )\n"
        '    return ""\n'
    )

    with_helper: Final = (
        streaming_original
        if "def _publicai_extract_delta_text(" in streaming_original
        else _replace_exact(
            streaming_original,
            old="\nclass CustomStreamWrapper:",
            new=f"{helper_def}\n\nclass CustomStreamWrapper:",
            label="streaming_handler.py helper insertion before CustomStreamWrapper",
        )
    )

    with_non_empty: Final = _replace_exact(
        with_helper,
        old=(
            '            "content" in completion_obj\n'
            '            and (isinstance(completion_obj["content"], str) and len(completion_obj["content"]) > 0)\n'
        ),
        new=(
            '            "content" in completion_obj\n'
            '            and _publicai_is_non_empty_chunk_content(completion_obj["content"])\n'
        ),
        label="streaming_handler.py is_chunk_non_empty list content support",
    )

    streaming_patched: Final = _patch_streaming_accumulation(with_non_empty)
    _write_validated_python(streaming_target, streaming_patched)


def _patch_streaming_accumulation(content: str) -> str:
    inline_anchor: Final = 'self.response_uptil_now += choice.delta.get("content", "") or ""'
    inline_replacement: Final = (
        'self.response_uptil_now += _publicai_extract_delta_text(choice.delta.get("content", "") or "")'
    )
    helper_anchor: Final = 'self.response_uptil_now += content if isinstance(content, str) else ""'
    helper_replacement: Final = "self.response_uptil_now += _publicai_extract_delta_text(content)"

    has_inline: Final = inline_anchor in content or inline_replacement in content
    has_helper: Final = helper_anchor in content or helper_replacement in content
    if not has_inline and not has_helper:
        raise CustomizationError(
            "Anchor not found for streaming_handler.py response_uptil_now accumulation "
            "(checked both inline choice.delta and _accumulate_streamed_delta shapes)"
        )

    after_inline: Final = content.replace(inline_anchor, inline_replacement)
    return after_inline.replace(helper_anchor, helper_replacement)


def apply_slack_alerting_fix(repo_root: Path) -> None:
    overlay_src: Final = OVERLAY_DIR / "litellm/proxy/publicai_client_error_filter.py"
    overlay_dst: Final = repo_root / "litellm/proxy/publicai_client_error_filter.py"
    if not overlay_src.is_file():
        raise CustomizationError(f"Missing overlay module: {overlay_src}")

    overlay_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(overlay_src, overlay_dst)
    _write_validated_python(overlay_dst, overlay_dst.read_text(encoding="utf-8"))

    utils_target: Final = repo_root / "litellm/proxy/utils.py"
    if not utils_target.is_file():
        raise CustomizationError(f"Missing target file: {utils_target}")

    utils_original: Final = utils_target.read_text(encoding="utf-8")
    import_line: Final = "from litellm.proxy.publicai_client_error_filter import is_publicai_client_error_exception\n"

    with_import: Final = (
        utils_original
        if import_line in utils_original
        else _replace_exact(
            utils_original,
            old="def _is_client_error_exception(",
            new=f"{import_line}\n\ndef _is_client_error_exception(",
            label="proxy/utils.py client error filter import",
        )
    )

    utils_patched: Final = _replace_exact(
        with_import,
        old=(
            "        if AlertType.llm_exceptions in self.alert_types "
            "and not _is_client_error_exception(original_exception):\n"
        ),
        new=(
            "        if AlertType.llm_exceptions in self.alert_types and not is_publicai_client_error_exception(\n"
            "            original_exception,\n"
            "            error_type=error_type,\n"
            "            upstream_is_client_error=_is_client_error_exception(original_exception),\n"
            "        ):\n"
        ),
        label="proxy/utils.py post_call_failure_hook alerting gate",
    )

    _write_validated_python(utils_target, utils_patched)


def apply_non_int_status_code_fix(repo_root: Path) -> None:
    convert_target: Final = repo_root / "litellm/litellm_core_utils/llm_response_utils/convert_dict_to_response.py"
    if not convert_target.is_file():
        raise CustomizationError(f"Missing target file: {convert_target}")

    convert_original: Final = convert_target.read_text(encoding="utf-8")
    normalize_helper: Final = (
        "\n"
        "def _normalize_error_status_code(raw_code: object, *, default: int = 500) -> int:\n"
        "    if isinstance(raw_code, bool) or raw_code is None:\n"
        "        return default\n"
        "    if isinstance(raw_code, int):\n"
        "        return raw_code if 100 <= raw_code <= 599 else default\n"
        "    if isinstance(raw_code, str):\n"
        "        stripped: Final = raw_code.strip()\n"
        "        if stripped.isascii() and stripped.isdigit():\n"
        "            parsed: Final = int(stripped)\n"
        "            if 100 <= parsed <= 599:\n"
        "                return parsed\n"
        "    return default\n"
    )
    with_convert_helper: Final = (
        convert_original
        if "def _normalize_error_status_code(" in convert_original
        else _replace_exact(
            convert_original,
            old="\ndef convert_to_model_response_object(",
            new=f"{normalize_helper}\n\ndef convert_to_model_response_object(",
            label="convert_dict_to_response.py status code normalizer insertion",
        )
    )
    convert_patched: Final = _replace_exact(
        with_convert_helper,
        old=(
            "            if isinstance(error_obj, dict):\n"
            '                if "code" in error_obj:\n'
            '                    error_args["status_code"] = error_obj["code"]\n'
        ),
        new=(
            "            if isinstance(error_obj, dict):\n"
            '                if "code" in error_obj and error_obj["code"] is not None:\n'
            '                    error_args["status_code"] = (\n'
            '                        _normalize_error_status_code(error_obj["code"])\n'
            '                        if isinstance(error_obj["code"], (int, str))\n'
            "                        else 500\n"
            "                    )\n"
        ),
        label="convert_dict_to_response.py error_obj code normalization",
    )
    _write_validated_python(convert_target, convert_patched)

    utils_target: Final = repo_root / "litellm/utils.py"
    if not utils_target.is_file():
        raise CustomizationError(f"Missing target file: {utils_target}")

    utils_original: Final = utils_target.read_text(encoding="utf-8")
    utils_patched: Final = _replace_exact(
        utils_original,
        old=(
            "def should_retry(status_code: int) -> bool:\n"
            '    """\n'
            "    Retries on 408, 409, 429 and 500 errors.\n"
            "\n"
            "    Any client error in the 400-499 range that isn't explicitly handled "
            "(such as 400 Bad Request, 401 Unauthorized, 403 Forbidden, 404 Not Found, etc.) "
            "would not trigger a retry.\n"
            "\n"
            "    Reimplementation of openai's should retry logic, since that one can't be imported.\n"
            "    https://github.com/openai/openai-python/blob/af67cfab4210d8e497c05390ce14f39105c77519/src/openai/_base_client.py#L639\n"
            '    """\n'
            "    # If the server explicitly says whether or not to retry, obey.\n"
            "    # Retry on request timeouts.\n"
            "    if status_code == 408:\n"
            "        return True\n"
            "\n"
            "    # Retry on lock timeouts.\n"
            "    if status_code == 409:\n"
            "        return True\n"
            "\n"
            "    # Retry on rate limits.\n"
            "    if status_code == 429:\n"
            "        return True\n"
            "\n"
            "    # Retry internal errors.\n"
            "    if status_code >= 500:\n"
            "        return True\n"
            "\n"
            "    return False\n"
        ),
        new=(
            "def _coerce_retry_status_code(status_code: object) -> int:\n"
            "    if isinstance(status_code, bool):\n"
            "        return 500\n"
            "    if isinstance(status_code, int):\n"
            "        return status_code\n"
            "    if isinstance(status_code, str):\n"
            "        stripped: Final = status_code.strip()\n"
            "        if stripped.isascii() and stripped.isdigit():\n"
            "            parsed: Final = int(stripped)\n"
            "            if 100 <= parsed <= 599:\n"
            "                return parsed\n"
            "    return 500\n"
            "\n"
            "\n"
            "def should_retry(status_code: object) -> bool:\n"
            '    """\n'
            "    Retries on 408, 409, 429 and 500 errors.\n"
            "\n"
            "    Any client error in the 400-499 range that isn't explicitly handled "
            "(such as 400 Bad Request, 401 Unauthorized, 403 Forbidden, 404 Not Found, etc.) "
            "would not trigger a retry.\n"
            "\n"
            "    Reimplementation of openai's should retry logic, since that one can't be imported.\n"
            "    https://github.com/openai/openai-python/blob/af67cfab4210d8e497c05390ce14f39105c77519/src/openai/_base_client.py#L639\n"
            '    """\n'
            "    normalized_status: Final = _coerce_retry_status_code(status_code)\n"
            "\n"
            "    # If the server explicitly says whether or not to retry, obey.\n"
            "    # Retry on request timeouts.\n"
            "    if normalized_status == 408:\n"
            "        return True\n"
            "\n"
            "    # Retry on lock timeouts.\n"
            "    if normalized_status == 409:\n"
            "        return True\n"
            "\n"
            "    # Retry on rate limits.\n"
            "    if normalized_status == 429:\n"
            "        return True\n"
            "\n"
            "    # Retry internal errors.\n"
            "    return normalized_status >= 500\n"
        ),
        label="litellm/utils.py should_retry non-int status code normalization",
    )
    _write_validated_python(utils_target, utils_patched)

    router_target: Final = repo_root / "litellm/router.py"
    if not router_target.is_file():
        raise CustomizationError(f"Missing target file: {router_target}")

    router_original: Final = router_target.read_text(encoding="utf-8")
    if "def should_retry_this_error(" in router_original:
        router_patched: Final = _replace_exact(
            router_original,
            old=(
                '        status_code: Final = getattr(error, "status_code", None)\n'
                "        if status_code is not None and not litellm.should_retry(status_code):\n"
                "            # 401/403 are special cases - allow retry if multiple deployments exist (handled below)\n"
                "            if status_code not in (401, 403):\n"
                "                raise error\n"
            ),
            new=(
                '        status_code: Final[object] = getattr(error, "status_code", None)\n'
                "        if status_code is not None and not litellm.should_retry(status_code):\n"
                "            # 401/403 are special cases - allow retry if multiple deployments exist (handled below)\n"
                "            normalized_status: Final = (\n"
                "                int(status_code.strip())\n"
                "                if isinstance(status_code, str) and status_code.strip().isascii() "
                "and status_code.strip().isdigit()\n"
                "                else status_code\n"
                "            )\n"
                "            if normalized_status not in (401, 403):\n"
                "                raise error\n"
            ),
            label="litellm/router.py should_retry_this_error numeric string 401/403 check",
        )
        _write_validated_python(router_target, router_patched)
    elif not (repo_root / "litellm/router_rust/surface/retries.py").is_file():
        raise CustomizationError(
            "Anchor not found for litellm/router.py should_retry_this_error and Rust retries surface is absent"
        )


def _copy_validated_python(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    _write_validated_python(dst, dst.read_text(encoding="utf-8"))


def install_publicai_tests(repo_root: Path) -> None:
    if not TESTS_DIR.is_dir():
        raise CustomizationError(f"Missing Public AI test directory: {TESTS_DIR}")
    dst_dir: Final = repo_root / "tests/unit/publicai"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for test_file in sorted(TESTS_DIR.glob("test_*.py")):
        _copy_validated_python(test_file, dst_dir / test_file.name)


def apply_all(repo_root: Path) -> None:
    apply_multiple_request_ids(repo_root)
    apply_mistral_fix(repo_root)
    apply_slack_alerting_fix(repo_root)
    apply_non_int_status_code_fix(repo_root)
    install_publicai_tests(repo_root)


class _CliArgs(argparse.Namespace):
    repo_root: Path = Path.cwd()


def main(argv: Sequence[str] | None = None) -> int:
    parser: Final = argparse.ArgumentParser(
        description="Apply Public AI customizations onto an upstream LiteLLM release checkout."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Path to the LiteLLM repository root (defaults to current working directory).",
    )
    args: Final = parser.parse_args(argv, namespace=_CliArgs())
    repo_root: Final = args.repo_root.resolve()
    apply_all(repo_root)
    sys.stdout.write(f"Applied Public AI customizations cleanly to {repo_root}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
