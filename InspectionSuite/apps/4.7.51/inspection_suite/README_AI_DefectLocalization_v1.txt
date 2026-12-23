AI疑似缺陷定位圈 v1

功能：
1. Group OK/NG判定保持原逻辑。
2. 先做View贡献消融，再做Global/ROI逐slot消融。
3. 对NG View选择贡献最大的Global/ROI。
4. 用模型输入梯度在该区域内部寻找最强疑点。
5. 将位置映射回原始View坐标。
6. 主AI页和纯人工VIEW直接在原图上画红色椭圆圈。
7. 最高疑点标题会显示 View / ROI 来源，例如：
   图4  疑似位置:ROI3  ★最高疑点
8. 红圈只是“AI疑似位置”，不是目标检测模型的真实缺陷标注。
   主OK/NG判定即使定位层失败也不会受影响。

性能：
- 逐Global/ROI消融只运行轻量分类Head。
- NG时额外做一次梯度反传用于定位，所以NG Sample会比纯分类稍慢。
- OK Sample不做定位反传，不增加这部分开销。

替换文件：
classification_ai/
  __init__.py
  convnext_runtime.py
  defect_overlay.py
vision_review/
  manual.py
  ai_assist.py
  imagepanel.py
