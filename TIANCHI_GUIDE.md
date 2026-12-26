# Tianchi 532538 (CAD2BIM) 60-Second Guide / 60 秒参赛指南

Competition: 2nd International Engineering Intelligence Competition, CAD+ Track: CAD2BIM (Race ID `532538`, hosted by Arcplus / 华建集团).
Official page: https://tianchi.aliyun.com/competition/entrance/532538

## Key Facts (verified from Tianchi API)

- Prize pool: 50,000 RMB pre-tax for CAD2BIM (1st: 25,000, 2nd: 15,000, 3rd: 10,000); 100,000 RMB across the CAD+ track with PNG2SVG (`532537`).
- Eligibility: open to all (`needStudent: false`), team size 1 to 5.
- Schedule: preliminary deadline `2027-02-15 23:59:59`, top 10 advance; semifinal code package due `2027-02-26`; closed-network evaluation and expert review `2027-02-16` to `2027-03-11`; final results `2027-03-12`.
- Submission limit: 3 uploads per day, max 100 MB zip, `001.ifc` to `010.ifc` directly at the zip root (no nested folders).
- Scoring: invalid or empty IFC gets 0; valid models are converted to 3D sampled point sets per class (8 classes, 12.5% each) with a 0.05 m (50 mm) distance tolerance, averaged as `S_k = (100 / C) * sum(F1_c)` per case and mean across 10 cases.
- Semifinal rule: runs offline in a closed intranet with no manual modeling or hardcoded geometry. This engine works offline on Python 3.10+ with zero native binary dependencies.

## English Steps

1. Sign in to Tianchi, open Race `532538`, register and accept the rules.
2. Download `AI4E-2026-sample-cad2bim.zip` (5 labeled cases `001` to `005` with `reference.ifc`) and `AI4E-2026-preliminary-cad2bim.zip` (10 test cases `001` to `010`).
3. Install this repo: `pip install -e ".[dev]"` (or run offline with pure Python using `PYTHONPATH=src python3 -m cad2bim.cli`).
4. Debug against the 5 public sample cases and check official 50 mm F1:
   `cad2bim run --arch sample/001/input/architecture.dxf --struct sample/001/input/structure.dxf --instruction sample/001/instruction.md --out out/001.ifc --preview out/001.html`
   `cad2bim score --pred out/001.ifc --ref sample/001/reference.ifc --tol 50`
5. Generate the preliminary flat-root submission zip:
   `cad2bim batch --dataset-dir /path/to/AI4E-2026-preliminary-cad2bim --out submission.zip`
6. Confirm zip contents with `unzip -l submission.zip` (must list `001.ifc` through `010.ifc` with no directory prefix), then upload on Tianchi.

## 中文步骤

1. 登录阿里云天池，进入赛题 `532538`（基于 CAD 图纸的 BIM 重建 CAD2BIM）并完成报名。
2. 下载公开样题 `AI4E-2026-sample-cad2bim.zip`（含 `001` 至 `005` 及 `reference.ifc`）和初赛测试集 `AI4E-2026-preliminary-cad2bim.zip`（`001` 至 `010`）。
3. 安装项目：`pip install -e ".[dev]"`（无外网或复赛封闭环境可直接用纯 Python 运行 `PYTHONPATH=src python3 -m cad2bim.cli`）。
4. 在公开样题上对照调试并计算 50 mm 容差 F1：
   `cad2bim run --arch sample/001/input/architecture.dxf --struct sample/001/input/structure.dxf --instruction sample/001/instruction.md --out out/001.ifc --preview out/001.html`
   `cad2bim score --pred out/001.ifc --ref sample/001/reference.ifc --tol 50`
5. 一键批量生成初赛提交包（自动平铺 `001.ifc` 至 `010.ifc` 于 ZIP 根目录，无多余外层目录）：
   `cad2bim batch --dataset-dir /path/to/AI4E-2026-preliminary-cad2bim --out submission.zip`
6. 用 `unzip -l submission.zip` 检查压缩包根目录确认为 `001.ifc` 至 `010.ifc` 后上传至天池排行榜。

## Suggested Tuning on Real Drawings

- Inspect `report.json` (`sheet_stats` and `repairs`) for each sample case to verify axis labels, storey elevations, and any unmatched layers.
- Extend `_LAYER_CATEGORY_RULES` in `src/cad2bim/dxf_ingest.py` if a firm uses custom layer prefixes.
- Refine `instruction_parser.py` and section regexes in `src/cad2bim/reconstruct.py` if beam/column/door/window schedules appear inside tables or blocks.
- Double-check exported `.ifc` files in Revit, BlenderBIM, or FreeCAD/IfcOpenShell on at least one sample case before finalizing your pipeline for the semifinal closed-network code package due `2027-02-26`.
