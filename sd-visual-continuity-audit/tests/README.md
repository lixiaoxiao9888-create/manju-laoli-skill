# 追踪审计器测试说明

运行：

```powershell
python -m unittest discover -s sd-visual-continuity-audit/tests
```

当前验收覆盖剧本对白到分镜/投喂文本的匹配、缺句提示、镜号缺口和状态变化人工复核提示。状态动词仅生成复核候选；不证明人物/场景视觉连续，也不取代漫剧老李自带的 `validate_episode.py`、`validate_prompt.py`、`gate_check.py` 与人工审片。

图像级审查仅在实际提供并可查看帧图时执行；缺少帧时报告必须标记未进行图像/视频核验。
