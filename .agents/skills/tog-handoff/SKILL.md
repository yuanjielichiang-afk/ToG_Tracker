---
name: tog-handoff
description: >-
  Standard operating procedure for ToG_Tracker session handoff, automatic HANDOFF.md updates, clean Git commits/pushes to origin/main, and resuming development in a fresh conversation. Use when completing verified improvements ("準備交接", "產生 handoff") or resuming from an existing handoff ("讀取 handoff", "接續開發").
---

# ToG_Tracker Session Handoff & Clean Git Workflow

Follow this procedure whenever finishing a verified improvement milestone or starting a new session.

## Part A: Post-Verification Auto-Handoff & Git Push

Run this checklist automatically after verifying `Overflow = 0` and confirmed metric/workflow improvement:

1. **Read Format Reference**: Keep [`HANDOFF.md`](../../../HANDOFF.md) strictly structured into the 5 required sections defined in [`交接規範.md`](../../../交接規範.md):
   - `1. 目前階段與最新 Git Commit`
   - `2. 已定案的架構與關鍵參數（不可隨意更動）`
   - `3. 最新基準測試關鍵數據（全程 Overflow = 0）`
   - `4. 未解決問題與踩坑紀錄（避免重蹈覆轍）`
   - `5. 下一步行動清單（Next Steps）`
2. **Stage Only Clean Deliverables**:
   Never stage `normal_mode_output/`, `ablation_output/`, `experiments/`, or `.raw` data files. Stage only tracked source, config, batch runners, docs, and `reports/*_latest/` summaries:
   ```powershell
   git -C "C:\PROJECT\ToG_Tracker" status --short
   git -C "C:\PROJECT\ToG_Tracker" add AGENTS.md .agents/skills/tog-handoff/SKILL.md cfg/ fixed_point_core.py run_normal_mode.py run_ablation.bat HANDOFF.md
   git -C "C:\PROJECT\ToG_Tracker" diff --cached --stat
   ```
3. **Commit & Push Without Asking**:
   ```powershell
   git -C "C:\PROJECT\ToG_Tracker" commit -m "<conventional concise summary>"
   git -C "C:\PROJECT\ToG_Tracker" push origin main
   git -C "C:\PROJECT\ToG_Tracker" rev-parse --short HEAD
   ```
4. **Report**: Include the verified short commit hash and clickable `file:///` links in the final Traditional Chinese reply.

## Part B: Resuming in a New Conversation

When the user says `讀取 handoff` or `接續開發`:
1. Read `HANDOFF.md` and the latest report referenced in Section 1/3 (e.g., `reports/leo_postproc_latest/leo_postproc_report.md`).
2. Summarize current state, key constraints, and the first Next Step in <= 5 plain-language lines before editing code.
