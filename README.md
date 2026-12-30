# VR-PLE | Does the file still pass after the repair?

An agent for [Physical-Engineering’s Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam). A file that passed yesterday can fail after today's edit. VR-PLE saves the evidence for each check, reads the written file back and can restore an earlier version when a later edit breaks the design.

## What this release demonstrates

The included [manifest](artifacts/manifest.json) records one locally graded development task, `data-center-site-model`. The automatic grader returned **1.0 out of 1.0**. Two local Qwen3 4B profiles produced identical 9,314-byte IFC files. Only the Instruct export is included. With the other 28 tasks missing, the implied development mean would be **0.03448** if regrading agrees. The organizers grade the submissions independently.

The [generated final message](artifacts/data-center-site-model/final_message.md) overstates the evidence. It claims minimum cost and unqualified compliance. The program evaluated a finite set of layouts against an interpretation of the brief. The score establishes neither a global optimum nor engineering approval. The generated message remains unedited to preserve the original capture.

| Local model | Input tokens | Output tokens | Agent seconds | Site score |
| --- | ---: | ---: | ---: | ---: |
| Qwen3 4B Instruct | 1,253 | 243 | 323 | 1.0 |
| Qwen3 4B | 1,255 | 768 | 516 | 1.0 |

The planner produced the file before requesting model feedback. When the site passed the local checks, the compact model profile could critique the draft without editing it. This distinction matters when interpreting the model comparison. Neither solver used a paid API.

## Following a file through the agent

1. The evaluator starts [serve.py](serve.py). [taskbridge.py](taskbridge.py) handles the session, cancellation, task files and application calls. [gateway.py](gateway.py) tracks model requests and token use.
2. [harness.py](harness.py) inventories available evidence and tools. A registered output identifies its destination, source, revision, scope, units and acceptance criteria.
3. [review.py](review.py) snapshots registered sources, reopens the saved file, and checks for missing, changed or conflicting evidence. [inspectors.py](inspectors.py), [numeric.py](numeric.py) and [clearance.py](clearance.py) handle supported checks. A failed or unresolved check prevents the file from becoming an accepted snapshot.
4. After a model edit, the agent may return concrete findings for repair. If a later result is worse, it can restore a previously accepted draft while the source evidence is still current. A separate recovery path protects an intact preliminary ZIP without promoting it to an accepted design.

### Two-phase campus

[site_plan.py](site_plan.py) constructs layouts for a restricted type of rectangular parcel with southern access, an eastern power supply, two halls and supporting structures. It reads the program, costs and constraints from the task. It varies street position, building proportions, equipment order and utility placement. [site_checks.py](site_checks.py) checks access, geometry, sound, connections, drainage and route limits at both stages of construction. The search prioritizes violations, then margin and final weighted route length. The recorded run checked 1,450 complete proposals, 224 of which cleared the local checks.

[site_ifc.py](site_ifc.py) writes the model. [site_reopen.py](site_reopen.py) traces STEP relationships and compares the saved geometry to the selected design. The reader supports a limited IFC subset. Its exact byte comparison can reject an equivalent edit. The starter check can miss pre-existing objects. Use isolated benchmark copies only.

### Engineering packages

[package_review.py](package_review.py) coordinates preliminary calculations and workbook checks. [loadpath.py](loadpath.py) compares applied forces and moments. [sheet_audit.py](sheet_audit.py) flags gaps such as a worksheet with headings but no data. These checks leave support reactions, capacity, detailing and design adequacy open. The [earlier wind release](https://github.com/VR-7-TECH/VR-PLE/commit/79237c50f88f1de37858ec5ed90b6b550ae92d22) scored zero locally. Its output belongs to that earlier code.

## Reproduction and limits

Use the [reference kit](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3) and its [setup guide](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/README.md). From the kit checkout with the repository alongside it, the first two commands check configuration and files. The third runs the grader in Docker with authorized access to the development tasks.

```bash
uv run python -m kit validate ../VR-PLE
uv run python -m kit artifacts ../VR-PLE
uv run python eval/run.py --artifacts ../VR-PLE --tasks data-center-site-model
```

The [competition configuration](submission.yaml) selects Claude Opus 5.5 via Google Cloud. The published kit can flag two differences from the captured local harness, the README and the model configuration. The 26 Python files match the measured source. The compact local profile used a maximum of five calls with up to 768 generated tokens per call. The competition profile allows tool-driven edits, up to 64 calls, 32,000 generated tokens per call and 1.5 million total tokens, subject to the evaluator deadline. Sponsored execution remains unmeasured. A full `uv run python -m kit check ../VR-PLE` requires a configured provider and can incur charges.

For local reproduction, use an isolated copy and the kit's [local model instructions](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/docs/local-models.md) with `openai-compatible/qwen3:4b-instruct` and an authenticated local Ollama endpoint. Keep private inputs, credentials and raw traces outside Git. The evaluator starts with a fresh task container. The agent does not consult stored outputs.

## Attribution

Apache-2.0. This project adapts Google LLC's [Python samples](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3/sample_submissions) and preserves upstream notices. This is benchmark research. It carries no professional sign-off.
