# Starting work on one Oratrice module

Use the public repository as the starting point for each module. A release
tag pins the exact source used to package a version. Use the latest `main`
for new development and record its commit before making changes.

```powershell
git clone https://github.com/leoxu0507-glitch/oratrice.git
cd oratrice
git status --short --branch
git rev-parse HEAD
```

Read [the working agreements](../AGENTS.md), then pick the row for your change.
Follow the [Windows setup](../README.md#install-and-configure-on-windows) for
the Python environment. The offline tests use fixtures and need no model weights.
Browser behavior tests use Node's built-in test runner.

| Module | Source and contract | First offline check from the repository root |
| --- | --- | --- |
| Configuration and lifecycle | [Core](../core), [launcher](../launcher), [launcher contract](architecture/LAUNCHER.md) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_runtime.py tests/test_launcher_orchestrator.py` |
| Routing | [Router](../router), [policy](architecture/ROUTER_POLICY.md) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_router_contract.py tests/test_router_policy.py` |
| Providers and gateway | [Providers](../providers), [OpenAI-compatible transport](architecture/OPENAI-COMPAT.md) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_provider.py tests/test_litellm_gateway.py` |
| API and delivery | [API](../oratrice_api), [HTTP contract](architecture/API.md) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_chat_settings.py tests/test_q6_delivery.py` |
| Web chat and retention | [Web client](../frontends/web), [browser data contract](architecture/API.md#bundled-ui-retention-and-export) | `node --test tests/web_chat.test.cjs tests/conversation_store.test.cjs` |
| Status companion | [Pet client](../frontends/pet), [status endpoint](architecture/API.md#get-status) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_m15_pet_client.py tests/test_m15_pet_ui.py` |
| Windows setup and release | [Setup and packaging scripts](../scripts), [release contract](architecture/RELEASE-CONTRACT.md) | `.\.venv\Scripts\python.exe -m pytest -q tests/test_m10_local_config.py tests/test_m16_release_package.py` |

**Suggested first message in a new chat**

> Work on [module] at [repository URL and starting commit]. Read AGENTS.md
> and docs/MODULE-HANDOFF.md. The requested change is [one outcome]. It is
> complete when [observable acceptance criteria]. Inspect the implementation
> and existing tests before choosing the smallest change that meets them.

**When the module is ready to share**, include the accepted source and tests,
the changed public contract or setup steps, and the verification evidence in
the same reviewed change. Record the command, result, and any hardware-specific
limits. Put user-visible changes in the [changelog](../CHANGELOG.md) and link
release evidence from the [release notes](releases). Keep unfinished work and
raw private runs local. Publish portable examples with placeholders for
operator paths and credentials. A new contributor should be able to reproduce
the supported workflow from the tag and documented prerequisites.
