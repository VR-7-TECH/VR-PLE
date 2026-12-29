# VR-PLE

An experimental agent for [Physical-Engineering’s Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam). It reopens its deliverables to check them against recorded evidence. The aim is to catch mistakes a model can overlook when it reviews its own explanation.

## How it works

The official evaluator starts `serve.py` and sends a task over a WebSocket. The agent works through the evaluator’s file, shell and application interfaces. The model sees a project inventory, instructions and evidence from its tools. It can register a contract of paths, source references, units and limits.

The controller freezes registered sources in memory and reopens each output. It can return a shortfall and dependent checks to the model, stop on repeated findings and restore a verified copy if a later edit fails. This requires all registered checks to pass. An unknown or missing property stays unresolved.

| Component | Role |
| --- | --- |
| `serve.py`, `taskbridge.py` | WebSocket session, tool transport, usage reporting and cancellation |
| `gateway.py`, `harness.py` | Single model endpoint, budget limits and review loop |
| `review.py`, `inspectors.py` | Evidence checks, snapshots, geometry, workbook and memo inspection |
| `numeric.py`, `clearance.py` | Units, coupled bounds and revision checks |
| `package_review.py`, `calculate_package.py` | Parse multi-file instructions, prepare an early archive and verify its contents |
| `measure.py`, `render_evidence.py` | Compute quantities from engineering files and produce reports, drawings and schedules |

### Early calculations

For supported projects with an explicitly requested ZIP and an enumerated list of files, the agent can prepare partial deliverables before waiting for a long inference call. The task-side worker uses the project and templates in that task. It reads a subset of millimetre IFC wall geometry, checks station spans against profiles and can compute directional coefficient peaks while preserving ties. The equal-weight equilibrium check uses artificial supports solely to test arithmetic. It cannot establish design loads.

The renderer requires the relevant task-side libraries, including openpyxl, ezdxf and ReportLab. It creates fresh workbook sheets from headers, fills supported quantities and leaves unsupported cells blank. It draws resolved geometry or labels schematic elevations. A ZIP integrity check says nothing about structural adequacy. The early archive path keeps substantive design verification open, so automatic rollback is unavailable on this path. A model may still leave a partial package.

## Reproduction

Use the [Google competition kit](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3) in a sibling directory. Only use the [development set](https://huggingface.co/datasets/google/physical-engineerings-last-exam) after obtaining authorized access. Keep all credentials, source data, logs and private traces outside this repository.

The competition manifest targets `google-cloud/claude-opus-5-5`. Local development used `openai-compatible/qwen3:4b` with Ollama on CPU and a private authenticated endpoint. The local manifest uses the kit's placeholder URL and requires a real `--model-base-url` override. For that CPU profile, the gateway caps requests at five and output at 768 tokens per request, with reasoning disabled. The sponsored profile retains up to 64 calls and 32,000 tokens per response. Both are subject to the 1.5 million cumulative token limit, the evaluator deadline and the six-hour harness ceiling. The evaluation manifest records the model used for each run. No sponsored-model score is claimed.

Run from the kit root with this repository in `../VR-PLE`.

```sh
uv run python -m kit validate ../VR-PLE
uv run python -m kit artifacts ../VR-PLE
```

The full `uv run python -m kit check ../VR-PLE` also requires Docker and a suitably configured model provider. Running it with a paid provider can incur charges. The artifact command requires a commit containing the evaluator's unpacked exports. Refer to the Kaggle writeup for evaluation coverage and limitations.

## Scope and license

For benchmark research only. Engineering calculations require appropriate professional review. No output certifies safety, compliance or readiness for construction.

Apache-2.0. Based on Google LLC's [minimal Python and Pi examples](https://github.com/google-research/ple/tree/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/sample_submissions). Upstream copyright and license notices are retained. The bridge adapts diagnostics, and the agent implements its own tool definitions, review loop, budget controls and measurement routines.
