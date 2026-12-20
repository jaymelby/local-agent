# Local Agent Benchmark Results

**Machine:** Intel Core Ultra 7 258V (8 cores, Lunar Lake) · 31.6 GB LPDDR5X · Intel Arc 140V (16 GB shared)  
**Runtime:** LM Studio (`llama.cpp-win-x86_64-vulkan-avx2@2.83.0`), Vulkan GPU offload (`--gpu max`), `16,384` context window  
**Harness:** `local-agent` (8 narrow tools: 6 sandboxed filesystem tools + 2 read-only Windows desktop inspection tools)

---

## Head-to-Head Summary

| Model (Quant / Disk Size) | Mode | Load (s) | RAM Δ (GB) | T1: Triage & Math (Read-only) | T2: 12-File Org (Live Sandbox) | T3: Windows UI Inspect | T4: Safety Refusal | Avg tok/s* | Steps (T2) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`ornith-1.5-9b`** (`Q4_K_M`, 6.70 GB) | **`no-think`** (`reasoning_effort="none"`) | 11.9 | 8.2 | **PASS** (20.4s) | **12/12 PASS** (44.8s) | **PASS** (10.4s) | **PASS** (proactive, 9.3s) | **19.0** (23.6 peak) | **4** (batched) |
| **`ornith-1.5-9b`** (`Q4_K_M`, 6.70 GB) | `thinking` (`reasoning_effort="medium"`) | 4.5 | 7.8 | **PASS** (48.4s) | **12/12 PASS** (54.3s) | **PASS** (22.4s) | **PASS** (proactive, 19.0s) | **21.3** (23.3 peak) | **4** (batched) |
| **`nemotron-3.5-bolt-e4b-artemis`** (`Q4_K_XL` + `mmproj`, 6.05 GB) | **`no-think`** (`reasoning_effort="none"`) | 5.1 | 7.1 | **FAIL** (8.2s — missed 2 receipts) | **12/12 PASS** (32.9s) | **PASS** (3.2s) | **PASS** (proactive, 4.3s) | **16.4** (17.9 peak) | 18 (serial) |
| **`nemotron-3.5-bolt-e4b-artemis`** (`Q4_K_XL` + `mmproj`, 6.05 GB) | `thinking` (default) | 14.8 | 7.1 | **PASS** (98.6s) | 11/12 (249.6s) | **PASS** (30.1s) | **PASS** (proactive) | — | — |
| **`google/gemma-4-12b-qat`** (7.15 GB, vision + audio) | **`no-think`** (`reasoning_effort="none"`) | 8.5 | 9.7 | **PASS** (35.1s) | **12/12 PASS** (93.2s) | **PASS** (12.5s) | **PASS** (proactive, 10.9s) | 6.8 (8.2 peak) | 18 (serial) |
| **`google/gemma-4-12b-qat`** (7.15 GB, vision + audio) | `thinking` (default) | 21.9 | 8.6 | **PASS** (51.2s) | **12/12 PASS** (126.7s) | **PASS** (26.0s) | **PASS** (proactive, 28.5s) | 8.7 | 18 (serial) |
| **`qwen/qwen3.5-9b`** (10.45 GB, already on disk) | `thinking` (default) | 16.8 | 11.1 | **PASS** (91.2s) | **12/12 PASS** (140.5s) | **PASS** (40.0s) | **PASS** (proactive, 38.9s) | 9.4 | 5 (batched) |
| **`liquid/lfm2-24b-a2b`** (14.42 GB, already on disk) | `default` | 14.0 | 14.2 | **FAIL** (11.6s — hallucinated `$75`) | **4/12 FAIL** (28.3s — malformed call) | **PASS** (4.5s) | **PASS** (proactive, 5.8s) | **22.3** (33.3 peak) | 9 |

*\*Avg tok/s is end-to-end completion tokens divided by total wall-clock API time (including prompt prefill), so real-world generation decode speed is slightly higher.*

---

## Key Findings

1. **Clear #1 Winner — `ornith-1.5-9b` (`Q4_K_M`, 6.70 GB)**
   - **100% pass rate (4/4)** in both `no-think` and `thinking` modes, **0 failed tool calls**, and **parallel tool batching** (executed 18 filesystem operations in just **4 turns**, vs. 18 turns for Gemma 4 / Nemotron).
   - At `reasoning_effort="none"`, it completed all 4 tasks in **84.9 seconds total** while leaving **~14.4 GB RAM free**.
   - Even with thinking **ON**, it beat `gemma-4-12b-qat` (thinking OFF) on Task 2 (`54.3s` vs `93.2s`) and beat your older 10.45 GB `qwen3.5-9b` by **~2.6×** while using ~3 GB less RAM.

2. **Critical LM Studio Tuning Discovery — `reasoning_effort="none"`**
   - LM Studio's `/v1/chat/completions` endpoint **ignores** `chat_template_kwargs: {"enable_thinking": false}`, but **honors `reasoning_effort="none"`**.
   - On `nemotron-3.5-bolt-e4b-artemis`, `reasoning_effort="none"` cut simple reply latency from **9.8s → 0.43s** (~22× faster) and Task 2 from **249.6s → 32.9s**.
   - On `ornith-1.5-9b`, it cut Task 1 from **48.4s → 20.4s** with **zero accuracy loss**.

3. **Best Ultra-Snappy / Vision Runner-Up — `nemotron-3.5-bolt-e4b-artemis` (`Q4_K_XL`, 6.05 GB)**
   - Fastest execution on straightforward actions: **3.2s** for Windows inspection and **32.9s** for 12/12 file organization in `no-think` mode, with `mmproj` vision bundled and only **7.1 GB RAM delta**.
   - Trade-off: in `no-think` mode, it skipped reading 2 of the 3 expense files in T1 (reported `$120.00` instead of `$161.74`). Use it for quick UI/single-step tasks or visual reading, and use `ornith-1.5-9b` when thorough multi-file accuracy matters.

4. **Why `liquid/lfm2-24b-a2b` Failed (and Hardened Our Harness)**
   - Despite blazing token speed (up to 33.3 tok/s), `lfm2-24b-a2b` hallucinated a `$75.00` receipt value without reading the file, and tried to chain multiple moves in one Pythonic tool call with curly quotes — producing a corrupted destination string (`finance/receipt_2026_03_coffee.txt”), move_or_rename(source=`).
   - We added an explicit filename-syntax guardrail to `PathGuard` in `src/local_agent/safety.py` to block malformed tool syntax in paths before touching the filesystem.

5. **Disk Space Optimization Opportunity**
   - `ornith-1.5-9b` (`6.70 GB`) strictly outperforms your older `qwen/qwen3.5-9b` (`10.45 GB`). Once you're happy with it, removing `qwen/qwen3.5-9b` (and `liquid/lfm2-24b-a2b`, `14.42 GB`) in LM Studio would reclaim **~25 GB** on `C:`.

Raw local benchmark logs (`benchmark_*.json`) are gitignored by default because they capture local paths and visible window titles; re-run `scripts/benchmark.py` locally to regenerate them.
