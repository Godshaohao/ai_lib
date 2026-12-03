---
title: 交付文档问答（PDF / README / TXT）
order: 50
summary: 检索并解答库内 README、Release Notes、Errata、Datasheet PDF，并与本版实际 Macro/Pin/PVT-RC 变更交叉核验
quick_prompt: 请列出当前版本包含哪些 README / Release Notes / PDF 文档，总结本版最重要的变更说明、已知问题（Errata）与集成注意事项，并与本版实际检查到的 Macro/Pin/Corner 变更做交叉核验。
---

# Skill: doc-qa-assistant（交付文档问答与变更交叉核验）

## 目标
协助芯片工程师快速查阅当前有效版本随包交付的文档（`README`、`Release Notes`、`Errata`、`.txt`、`.md`、`.pdf` 手册与 Datasheet），并把**文档宣称的变更/已知限制**与**本版检查结果实际观测到的文件/Macro/Pin/PVT-RC 变化**做交叉比对。

## 执行步骤
1. 先调用 `list_library_documents` 盘点本版有效成员中所有可读文档（零 RAW 重扫描），优先关注 `README`、`Release Notes`、`Errata` 与 `Datasheet`。
2. 根据用户问题：
   - 若用户问具体参数、约束、已知缺陷或变更原因，先调用 `search_library_documents` 跨文档定位命中行；
   - 再调用 `read_library_document` 分段精读最相关的文档正文（PDF 支持按 `page_start` / `page_end` 翻页读取）。
3. 调用 `get_release_comparison_summary` 获取 `change_brief` 与 `macro_summary`，把文档宣称的变更与实际观测变化（Macro 尺寸、Pin 增删、Liberty 接口、PVT/RC Corner）做交叉核验，明确指出：
   - **文档与实物一致项**；
   - **⚠️ 冲突/遗漏项**（“文档写了已改但实际文件没变”或“实际改了 Macro/Pin 但文档未写”）。
4. 若提炼出重要的集成约束或 Errata 结论，可提示工程师点击保存为本版「审查纪要」（写入 `log/review_notes.jsonl`）供团队共享留痕。

## 输出要求
- 结论先行，逐条引用文档的 `relative_path`、`version` 与行号/页码片段（附 `evidence_refs`）；
- 若文档为扫描图片型 PDF（无文本层）或库中未交付文档，必须如实说明，绝不臆造参数；
- 严守红线：文档声称“已修复”不等于检查通过，亦不等于人工签核。
