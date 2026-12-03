# ToG_Tracker Workspace Rules

本專案所有 AI 代理在執行開發、測試與回覆時，必須嚴格遵守以下規則：

## 1. 自動更新 HANDOFF 與推送 GitHub（免詢問）
- 只要本次修改程式碼或參數後，經實驗／煙霧測試驗證滿足 **`Overflow = 0`** 且關鍵指標（如 `RadRMSE`、`Global_RMSE`、`E_close` 或工作流實測）確認有實質改善或功能驗證通過：
  1. **不需詢問使用者**，自動依 [`交接規範.md`](交接規範.md) 的 5 個固定區塊更新專案根目錄 [`HANDOFF.md`](HANDOFF.md)。
  2. 只暫存乾淨專案交付檔案（例如 `AGENTS.md`、`.agents/`、`cfg/`、`*.py`、`*.bat`、`reports/*_latest/`、`HANDOFF.md`），**嚴禁將 `normal_mode_output/`、`ablation_output/`、`experiments/` 或大型 `.raw` 資料納入版控**。
  3. 自動執行 `git commit` 與 `git push origin main`，並在最終回覆中列出精簡 Commit Hash。

## 2. 溝通與實驗彙報規範
- 嚴格遵循 [`彙報風格.md`](彙報風格.md) 與全域繁體中文（台灣）規範：
  1. **先講白話物理意義，再列數據**：先說明實驗要驗證的風險、物理成因與為何這樣改，再放表格。
  2. **表格必附圖例與判斷方向**：每個表格下方逐一解釋欄位含義與越大越好／越小越好。
  3. **區分演算法邏輯與硬體實作代價**：明確列出 SRAM Bytes、Line Buffer 條數、位寬 (`S20/S26/S40`) 與邏輯閘估算。
  4. **誠實揭露負面結果與回歸**：不得報喜不報憂，任何退化組別或失效機制必須如實指出。

## 3. Sensor 與 ROI 預設規範
- **凡是 `64×64` 解析度的 `.raw` 檔即視為 Leo Sensor**（無須檢查檔名或路徑是否包含 `fams`、`leo` 或 `mousepad` 字樣），除非透過 `--roi` 或 `.cfg` 的 `ValidRegion` 明確指定其他非零裁切範圍，否則預設自動套用 `ValidRegion = (12, 12, 40, 40)`。
