# ZAYA-IKE (Cloned ZAYA Command Suite Wired to IKE)

> **Note:** This repository is a dedicated clone of `TomeyGeneralCompany/ZAYA` wired directly to **IKE** (`TomeyGeneralCompany/IKE`) as its sovereign local AI runtime. The original `ZAYA` repository remains untouched.

## Quick Start with IKE (CPU / Zero GPU)

1. Point `IKE_MODEL_PATH` to your `.ike` binary (1.7B or 4B tier recommended) and start the local IKE bridge on `127.0.0.1:11435`:
   ```bash
   export IKE_MODEL_PATH="$HOME/.ike/ike-sovereign.ike"
   export IKE_REPO_PATH="$HOME/IKE"   # or pip install -e /path/to/IKE
   python3 integrations/all_by_devoll/ike_runtime.py
   ```
2. Start the ZAYA-IKE controller (`qwen_controller_server.py`) and services — they automatically route to `http://127.0.0.1:11435/api/chat` (`ike-sovereign:latest`, `NUM_CTX=4096`, `READ_CHUNK_BYTES=2400`) with strict JSON/Schema enforcement and verbatim READ-stage grounding.
3. **Zero-Retraining CPU Boosts (active automatically)**: Launches with `--int8` and `--threads 0` (auto-pinning physical cores — e.g. 4 threads on a 4c/8t CPU — override via `IKE_CPU_THREADS`), plus IKE's built-in DoLa layer contrasting and lossless Prompt-Lookup speculative decoding for faster, sharper grounded replies on older CPUs.
4. **4-Bit C++ AVX2 Fast Path (`.gguf`)**: Export your `.ike` binary with `python -m ancestor.gguf_backend export --ike ike-sovereign.ike --out ~/.ike/ike-sovereign-q4_k_m.gguf --quant q4_k_m` (or point `IKE_GGUF_PATH` to any 4-bit GGUF model) and `ike_runtime.py` will automatically launch IKE's C++ `llama.cpp` runtime (4x–8x faster on older CPUs, optional `IKE_CONTROL_VECTOR` steering).
5. **Heterodox Memory & Symbolic Core**: Set `IKE_KNN_STORE=~/.ike/knn_memory.iknn` (token-level Hopfield/kNN-LM datastore for `.ike`) and/or `IKE_KNOWLEDGE_DB=~/.ike/knowledge_graph.db` (explicit Datalog Knowledge Graph grounding) to expand domain recall and exact deduction with zero GPU retraining.

---

# El Grande

El Grande is a local operations and outreach application. Use it for job tickets, appointments, work orders, stock, purchasing, invoices, payments, the cashbook, prospect management, and email outreach. Shop and outreach records stay in local SQLite databases. Text inference runs through the local, stage-gated Qwen3 controller (`qwen3:4b`).

Install the Zorin/Debian package and open **El Grande** from the app menu. The shop desk binds to `127.0.0.1:8765`; local prospecting and outreach runs at `127.0.0.1:5050`. The installer starts the desk, outreach service, and local Qwen controller. Configure the sending mailbox and sender identity under **Settings → Email outreach**. The Manistee County prospects screen starts with the 54 saved contacts and can scan the Chamber member directory in resumable batches, discover public business websites, and look for published email addresses. It labels the source and county match, then locally verifies and qualifies eligible businesses. The controller extracts website evidence, assesses service fit, and fills a fixed template: greeting, Matthew DeVall’s introduction, All By DeVoll’s service summary, website-research transition, contact invitation, closing thanks, operator signature, and inline logo. Qwen receives only the bounded verified facts and controller-selected service recommendations, and writes the business-specific service-benefit paragraph. The contact block uses the configured business phone, email, and website. Each section must pass its controller gate before the sequence becomes sendable. No per-email review or approval is required. The Prospects page includes a website preview tool: enter a business name, category, and public website to run the same research and local-Qwen stages, then inspect all three final emails, evidence, service fits, and gate results. The preview does not send email, save a prospect, enter a campaign queue, or require SMTP credentials. The **El Grande Qwen email preview** GitHub Actions workflow also runs on every pull request. Add a public site under the four `Email preview ...` fields in the PR description; the check runs the proposed PR code on the El Grande laptop’s self-hosted runner against local Ollama and saves the three drafts, evidence, service fits, and gate results to the Actions Summary and a downloadable artifact. This runs against the PR merge ref, so it checks the change together with the current base branch and does not require installing the PR on the laptop. The workflow has a hard no-send configuration. To rerun a preview manually, use **Actions → El Grande Qwen email preview → Run workflow**, enter the website, and optionally choose a PR number; this also lets you rerun already-merged PR #79. The controller uses website and business-category details to infer plausible services from operating profiles, including waste pickup, cleanouts, scrap collection, construction debris, vehicle maintenance, and winter snow removal. It treats those as conditional opportunities, never as proof of a current need; a readable business is not rejected for omitting a service request. Enable **Automatic campaign sending** to let the timer send eligible sequences under the configured daily cap; replies pause sequences and opt-outs are suppressed. The owner-provided contact list is included only in user-specific installer builds and is not committed to the public source tree.

## Existing installations

Every pull request produces a final check named **Enforce email preview before merge**. It fails if input validation or the Qwen preview fails or is skipped, so one required status check can enforce the complete gate. The workflow is also under **Actions → El Grande Qwen email preview → Run workflow** for manual runs. Enter a public business website; leave the pull request number blank to test the newest merged or open PR, or enter a PR number to choose one (including merged PR #79). The workflow checks out that PR's code and runs its controller on the laptop runner against local Ollama, so the PR does not need to be installed on the laptop. The Actions Summary displays research, selected services, gate results, and all three email drafts. Each successful run also saves a downloadable HTML preview artifact for 30 days. If no public email is found, the preview says “No contact information provided on the website” and still includes the drafts. SMTP and autosend are disabled; the preview is not added to the live campaign queue and nothing is sent. The runner must be online, use the account with El Grande sender settings at `~/.config/el-grande/desk.env`, and have `qwen3:4b` available in local Ollama. Only public sender/template settings are loaded; the workflow starts the checked-out controller on an isolated temporary port and database, so it does not depend on the installed El Grande version or its running controller. To make the preview a true merge blocker, require **Enforce email preview before merge** in the repository’s `main` branch rules; workflow checks alone report results but do not prevent merging unless branch protection requires them.

The installer uses the existing El Grande database for shop records. See the [installer details](packaging/README.md) for the database path and backup guidance.

## Test and package

```bash
python3 -m unittest discover -s integrations/all_by_devoll -p 'test_*.py'
bash packaging/build-deb.sh
bash packaging/smoke-standalone.sh
```

All shop operations, prospecting, email outreach, and live Power Dialer modules in this repository are proprietary source code owned by Tomey General Company, LLC (`integrations/all_by_devoll/` and `outreach/`). Hosted language model providers are not used in active text inference paths; text tasks run through the local Qwen controller. Outbound calling is available via the built-in Power Dialer live phone bridge when configured under **Settings → Power Dialer**.

## License

El Grande is proprietary to Tomey General Company, LLC. See the [copyright notice](LICENSE).
