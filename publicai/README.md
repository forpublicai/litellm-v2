# Public AI Customizations for `litellm-v2`

This directory is the source of truth on `main` for Public AI customizations applied onto upstream `BerriAI/litellm` release tags by `.github/workflows/1_publicai_sync_and_build.yml`

The legacy `pai/multiple-request-ids`, `pai/mistral-fix`, and `pai/fix-llm-execptions-slack-alerting` branches are retired and are no longer fetched or merged by the build workflow. All customization changes, bug fixes, and regression tests must be submitted as PRs targeting `main` under `publicai/` (and `.github/workflows/1_publicai_sync_and_build.yml` if workflow changes are required)

## Layout

- `publicai/apply_customizations.py`: anchor-based patch applier that updates an upstream tag checkout, copies overlay modules, validates syntax with `ast.parse`, and installs Public AI unit tests into `tests/unit/publicai/`
- `publicai/overlay/litellm/proxy/publicai_client_error_filter.py`: client-error filter used by `ProxyLogging.post_call_failure_hook` to suppress Slack `llm_exceptions` alerts for client/auth/access/rate-limit/budget errors while keeping vendor and 5xx failures alerting
- `publicai/tests/`: Public AI regression test suite installed into `tests/unit/publicai/` during release builds
- `publicai/test_apply_customizations.py`: fast unit tests verifying anchor matching, idempotency, mixed streaming accumulation shapes, helper behavior, and fail-loud behavior on anchor drift

## How Releases Are Built

1. `.github/workflows/1_publicai_sync_and_build.yml` runs on `workflow_dispatch` (with an optional `upstream_tag` input, defaulting to the latest stable `vX.X.X` tag from `BerriAI/litellm`)
2. `sync-and-release` validates `publicai/test_apply_customizations.py`, checks out the upstream tag commit, applies `publicai/apply_customizations.py`, restores `.github/workflows` byte-for-byte from the dispatching commit on `main`, and creates a release commit via `git commit-tree` parented on the dispatching `main` commit (recording the upstream tag and SHA in the commit message) so `GITHUB_TOKEN` can push `pai_release/pai-vX.X.X` and `pai-vX.X.X-b<run>` without workflow-scope rejections
3. `test-targeted-unit` runs `tests/unit/publicai` alongside the touched upstream unit test suites (`test_streaming_handler.py`, `test_mistral_chat_transformation.py`, and `test_spend_management_endpoints.py`)
4. `build-and-push-database` builds and pushes the `linux/amd64` Docker image to `ghcr.io/forpublicai/litellm-v2`, resolving either `./docker/Dockerfile.database` (`v1.108.x` layout) or `./litellm/deploy/docker/Dockerfile` (`v1.115.x+` layout)

## Updating Customizations

1. Branch off `main` and edit the relevant patcher in `publicai/apply_customizations.py`, overlay module under `publicai/overlay/`, and regression tests in `publicai/tests/`
2. Run `python3 -B -m unittest publicai/test_apply_customizations.py`
3. Apply `publicai/apply_customizations.py` onto a temporary checkout of the target upstream tag, sync dependencies with `uv sync --frozen`, generate Prisma client, and run `pytest tests/unit/publicai` plus the targeted upstream unit tests
4. Open a Ready-for-Review PR targeting `main`. After merge, trigger `.github/workflows/1_publicai_sync_and_build.yml` via `gh workflow run`
