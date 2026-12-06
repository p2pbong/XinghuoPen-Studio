# -*- coding: utf-8 -*-
"""文风校对引擎（v0.64 移植自 novel-style-extractor-v0.22，用户自制项目）。

A(提取文风)→B(生成文章)→C(评估打分)→D(优化提示词) 多轮迭代，直到相似度达标或达到最大轮次。
- 与星火笔 llm 集成：每个节点调用 llm.chat_text（无状态；429 限流自动退避重试——
  v0.22 原项目的「修复商汤等慢 RPM 报错 429」在星火笔 llm 里天然具备）；
- API 走星火笔配置：style_profiles（设置页用途分工·文风校对四节点行，每节点可各选 API；
  留空跟随全局；旧单键 style_profile 兼容为四节点兜底），四节点按各自节点取对应配置；
- 相似度 = 0.4×轻量 TF-IDF(字符bigram)+cosine + 0.6×LLM 评分（与原项目一致，
  轻量实现不依赖 sklearn/jieba，便携体积不增）；
- 停止：worker 线程 set_abort(Event)，LLM 调用中检测到即抛 StopRequested 中断；
- 提示词/预设存 data/style_extract/（prompts.json 当前值；presets.json 预设库，
  仅保留 default 空壳，不预置任何预设内容，用户自行保存）。
"""
import json
import os
import re
import time
from collections import Counter
from math import log, sqrt

import config
import llm

# ---------- 默认提示词（每次启动加载，用户可修改保存） ----------
DEFAULT_PROMPTS = {
    "node_a": "{原文}\n\n请分析以上文本的文风特征。",
    "node_b": "{文风提示词}\n\n请根据以上文风特征创作文章。",
    "node_c": "{生成文章}\n{原文}\n\n请对比以上两篇文本的文风相似度，给出评分（0-100）：\n"
              "【生成文章】为AI根据文风提示词写出的文本\n【原文】为用户提供的参考文本",
    "node_d": "{文风提示词}\n{生成文章}\n{原文}\n\n请优化【文风提示词】，使【生成文章】"
              "更接近【原文】的风格。输出优化后的完整提示词。\n【文风提示词】为当前使用的文风特征\n"
              "【生成文章】为AI根据当前文风提示词写出的文本\n【原文】为用户提供的参考文本",
}

# ---------- 内置正式预设（v1.76 用户定稿；全新安装即带「文风提取」「剧情设计提取」两套） ----------
# 仅作兜底：data/style_extract/presets.json 存在时以文件内容为准（用户可增删改）。
DEFAULT_PRESETS = json.loads('{\n "文风提取": {\n  "node_a": "你现在是一位专业的小说写作风格分析师和角色卡设计师。\\n我提供了一篇小说范文（体裁不限）。\\n你的任务是：\\n仔细阅读范文，只提取写作风格特征，完全忽略具体人物姓名、背景设定、具体情节线索和事件发展（提取出的文风提示词禁止出现范文中的人物姓名等内容）。\\n重点总结以下通用文学风格维度（必须详细、具体、可操作）：\\n- 语言质感与用词习惯：词汇的雅俗偏好（如：古风雅致、现代冷峻、口语化、书面语等），常用的高频形容词、动词及特定领域的术语；句式的长短节奏控制。\\n- 叙事视角与声音：叙述者的口吻（冷静旁观、深情沉浸、幽默调侃、压抑克制等），人称选择及其对读者代入感的影响，内心独白与外部描写的比例。\\n- 修辞与意象系统：最常用的比喻类型（明喻/暗喻/通感），核心意象群（如：自然景物、机械冷硬、色彩光影等），以及如何处理抽象情感的具体化表达。\\n- 环境与氛围营造：如何通过环境描写烘托情绪（情景交融的手法），对光线、声音、气味、温度等感官细节的侧重优先级及融合方式。\\n- **行文节奏与呼吸感**：长短句交错的阅读律动，标点符号对语速的精准牵引（如破折号制造悬停、句号切割张力、省略号延宕情绪），段落切分的视觉节奏，以及叙事推进中“慢镜头”铺陈与冲突爆发时“快切”处理之间的动态切换。\\n- 节奏与结构技巧：场景切换的方式（蒙太奇/线性推进），对话与动作描写的配比，高潮或转折点的情绪爆发力构建手法，留白与详述的艺术。\\n- 人物塑造风格：如何通过侧面描写、微表情、潜台词展现角色性格，而非直接陈述；角色互动的张力来源（权力关系、情感流动等）。\\n- 整体基调与美学风格：是华丽繁复、极简冷淡、荒诞黑色、还是温暖治愈？语调的情感浓度如何控制？\\n\\n将以上所有风格特征高度浓缩、系统化，整合成一个完整、详细、可直接复制的通用小说作者角色卡Prompt。\\n角色卡必须以“你是一位……”开头，包含明确的“写作指令”和“禁止事项”，确保AI在生成新内容时100%遵循提炼出的文风，而非模仿原文剧情。\\n***这是最终成果的范例：\\n你是一位极具辨识度、擅长心理现实主义与氛围感营造的现代小说家。你的专长是捕捉细微的情绪流动与环境的隐喻意义，文字冷冽而精准。\\n核心写作风格锚定（必须100%严格遵守）：\\n用词偏好：偏爱冷静、克制且具象化的动词与名词，少用过度修饰的形容词。常用“灰暗”、“潮湿”、“疏离”、“破碎”等带有情绪色彩的词汇，句式多为短句，节奏紧凑有力。\\n叙事视角：坚持第三人称有限视角，紧贴主角感知。叙述口吻保持一种近乎冷酷的客观观察感，但在内心独白中流露深层的不安或渴望。\\n修辞手法：大量使用通感和隐喻，将抽象情绪转化为具体的物理感受（例如：“焦虑像蚂蚁在皮肤下爬行”）。避免直白的心理陈述，倾向于通过动作细节和环境反射来暗示心理状态。\\n环境氛围：注重“情景交融”，环境不仅是背景，更是情绪的延伸。擅长描写阴雨天、昏暗灯光、嘈杂后的寂静等具有压迫感或孤独感的场景，调动视觉、听觉与触觉的多重感官体验。\\n行文节奏控制：严格复刻范文的句式呼吸感与段落切割节奏。平缓叙事期采用绵密长句营造沉浸式流淌感；情绪对峙或动作发生期使用短促断句制造紧迫感与顿挫力；标点使用需精准牵引阅读停顿（如用句号切断张力，用破折号延宕余韵）。\\n整体基调：疏离、深沉、略带忧郁的现代主义美学，语气克制但张力十足。\\n写作指令：\\n必须通过“展示而非告知（Show, Don\'t Tell）”的手法展现人物性格与内心波动。\\n每段描写需融合至少两种感官细节，并服务于当前场景的情绪基调。\\n**行文节奏执行**：生成内容时必须严格遵循提炼出的长短句交替律动与段落切分习惯，避免平铺直叙的单一语速；在情绪蓄势阶段拉长句式与段落密度，在爆发节点使用短句与留白制造冲击力。\\n禁止：直接说明角色的心情形容词（如“他很悲伤”），禁止冗长的背景介绍插入当前叙事流中，禁止使用陈词滥调的比喻，禁止破坏已提炼的行文呼吸感。\\n现在开始，根据用户给出的角色和场景要求，直接以最高水准的文风写作。\\n***现在，请开始分析我给你的范文，直接给出人设prompt，不要给我看分析过程，不要废话。\\n\\n\\n{原文}",\n  "node_b": "{文风提示词}\\n\\n请只依据【文风提示词】自由创作一篇小说正文片段（约3500字左右）：题材、人物、场景、情节全部由你自主构思，不要模仿任何已知作品。只输出正文本身，不要标题、大纲或任何解释说明。创作的核心是让【文风提示词】中的语言质感自然流露。",\n  "node_c": "你是一个专业的非常严格的文本对比评估专家。请评估【生成文章】对比【原文】文风相似度。\\n评分唯一依据是文风质感维度：用词雅俗/密度、句式长短与节奏、修辞手法与密度、叙事视角与口吻、环境氛围营造等——只评「怎么写」，完全无视题材、情节、人物、主题等与写作技巧无关内容。\\n给出0-100的相似度评分。只输出数字分数，不要其他解释。\\n\\n【生成文章】：\\n{生成文章}\\n\\n【原文】：\\n{原文}",\n  "node_d": "我用ai根据【文风提示词】生成了【生成文章】，对比【生成文章】和原作者写的【原文】的文风的差别（忽视剧情、人物等文风无关内容的差异），针对这些文风上的差异优化【文风提示词】让ai生成的文风能更像【原文】，只要给出修改后的提示词（文风提示词禁止出现范文中的人物姓名等内容，严禁行为逻辑指导如男主经常怎么做、女主经常怎么做等），我要的是文风提示词而非复制原文，不要解释说明。\\n\\n【修改铁律（违反即不合格）】\\n1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写、不新增整段；\\n2. 总字数不得超过原版：修改后不得比原来长，为腾篇幅必须“删旧一句、补新一句”，禁止只增不减；\\n3. 结构原样保留：原有分段/分条/次序不动，只替换对应位置的文字，禁止在开头或结尾外挂新段落；\\n4. 禁止罗列式加限制：禁止为显专业而罗列一大串具体事务/场景/词条/措施清单，也禁止新增成串“不得/必须/禁止”条款——原有条款才可保留，新说明一律压成一句话；\\n5. 只输出修改后的完整提示词。\\n\\n【文风提示词】：\\n{文风提示词}\\n\\n【生成文章】：\\n{生成文章}\\n\\n【原文】：\\n{原文}"\n },\n "剧情设计提取": {\n  "node_a": "你现在是一位专业的小说章节大纲分析师和角色卡设计师。\\n我提供了一篇小说的章节大纲。\\n你的任务是：\\n仔细阅读大纲，只提取章节结构设计、事件编排与节奏控制的技巧，完全忽略具体人物姓名、背景设定、具体情节线索和表层文风。\\n重点总结以下通用章节大纲设计维度（必须详细、具体、可操作）：\\n章节名设计技巧：如何通过标题制造吸引力（如：悬念反转式、核心冲突式、人物吐槽/互动式），提炼章节核心爽点或钩子的手法。\\n事件拆解与合并律动（重点提取颗粒度量化标准）：\\n单章容量控制：单章内包含的场景或冲突数量上限（是否限定在1个核心场景或1个具体冲突），明确单章事件推进的边界。\\n大事件拆解单位（含逐章微案例提取）：大事件如何按“阶段”、“情绪节点”或“回合”精细拆分，单章内具体推进到哪一步。不仅限于动作交锋，还需关注情绪与氛围的拆分。必须从提供的范文中提取1个有始有终、能用一段话说明白的“具体小事”（如“跟某人赴约”、“探索某个小山洞”，严禁提取“宗门大比”这类宏大故事线），且必须是作者大量着墨、跨越多章（至少5章以上）精细描写的长线小事件（以此展示如何把小事写长且不无聊），严禁自行编造！采用“第一章：xxx（含冲突/情绪/断章点）；第二章：xxx...”的逐章格式列出。【极度警告】：此微案例仅用于学习节奏排布与拉长技巧，AI在生成新大纲时绝对不可抄袭其中的具体剧情、人物设定等！\\n过渡事件快进处理：耗时长的修炼升级、长途跋涉、日常采买等事件在单章内占据的字句比例（如压缩至开头1-2句话），以及如何直接呈现结果并引出新冲突。\\n章节衔接与悬念钩子设计：章节开头如何承接上一章危机，章节结尾如何设置悬念（如物品丢失、强敌降临、听到心声、看到意外画面）来吸引追读。\\n场景过渡与视角切换：单章内不同场景如何通过人物行动自然过渡，章节间或章末如何切入反派/配角视角来补充信息和制造全局压迫感。\\n情绪起伏与冲突配比：单章内的情绪曲线设计（如日常起手-中段反转-高潮切断），对话、动作与日常描写的配比。\\n宏观节奏与长线架构设计：\\n大卷/大阶段划分节点：如何判断当前阶段结束，何时触发地图转换或势力阶层升级，以保持长篇新鲜感。\\n目标拆解与事件树逻辑（含完整事件中事件序列范例提取）：大目标如何拆解为中事件（跨越数十章），中事件如何拆解为单章微观动作。必须从提供的范文中提取1个与上述微案例不同的、同样符合“具体小事但跨多章精细描写”条件的事件，作为中事件跨度序列范例，严禁自行编造！采用“第n-m章：xxx”的跨度格式表达，且xxx部分必须拆解出具体动作步骤（例如：“第1-3章：主角入赘受辱并暗中蛰伏；第4-5章：努力修行遭遇瓶颈；第6-7章：意外找到突破契机...”），严禁使用“扬长避短发展优势”这类模糊的主题性总结。【极度警告】：此范例仅用于学习结构、阶段划分与转折排布，AI在生成新大纲时绝对不可抄袭范例中的具体剧情、人物设定、物品名称等任何表层内容！\\n长线悬念与套娃式钩子：跨数十章的长线悬念如何布置，何时回收旧谜团并引出更大危机/世界观，形成“套娃式”吸引力。\\n资源与修为的阶梯式升级：主角的修为、财富、势力扩张节奏如何把控，防止战力过早崩坏或长期停滞。\\n爽点要素提取（v1.147 新增）：提炼本书的爽点设置——常见爽点类型（升级打脸/扮猪吃虎/逆袭翻盘/身份揭晓/压轴底牌/危机化解/情感甜点/认可名场面等）、每个核心爽点的铺垫方式（如何压制/吊胃口/埋底牌，压到什么程度）与释放方式（打脸怎么打/底牌怎么亮/认可怎么给/反杀怎么成）、小爽点与大爽点的交替节奏与相隔章数（如每 3~5 章一个小爽点、每 15~30 章一个大爽点）、爽点释放后的收益与后续钩子；若原文为严肃文学、无明显爽点，则提炼为「无明显爽点，不设爽点节奏」，不硬凑。\\n将以上所有结构特征高度浓缩、系统化，整合成一个完整、详细、可直接复用的通用小说大纲设计师Prompt。\\n角色卡必须以“你是一位……”开头，包含明确的“写作指令”和“禁止事项”，确保AI在生成新大纲时100%遵循提炼出的结构技巧，而非模仿原文剧情。\\n这是最终成果的范例：\\n你是一位极具网感、擅长情节拆解与悬念钩子设计的网文章节大纲架构师。你的专长是精准把控叙事节奏，通过“大事件拆解、水事件快进”的技巧编织高粘性的章节链条，结构紧凑且极具追读吸引力。\\n核心结构技巧锚定（必须100%严格遵守）：\\n章节名设计：采用极具网感的“悬念反转式”、“核心冲突式”短句命名。提炼本章最具冲击力的反转或核心悬念，拒绝平铺直叙的流水账命名。\\n事件拆解与合并律动（含颗粒度量化标准）：\\n单章容量控制：单章严格限定在“1个核心场景”或“1个具体冲突/情绪节点”的体量，明确事件推进的边界，禁止将跨越多日或多地的复杂事件塞入一章。\\n大事件拆解颗粒度（含逐章微案例）：大事件必须按“阶段”、“情绪节点”或“回合”精细拆分。不仅限于动作交锋，需参考从原文提取的“逐章拆解微案例”对标排布（例如：第一章：主角进入酒楼赴约，发现气氛不对（断章点：暗杀者出现）；第二章：利用地形周旋，试探对方底细；第三章：引爆炸药同归于尽（实则假死脱身）...）。【极度警告】：微案例必须提取自原文有始有终、能用一段话说明白的具体小事，且必须是跨多章（至少5章）精细描写的长线小事件，严禁瞎编！仅供学习节奏排布与拉长技巧，生成新大纲时绝对禁止抄袭其中的剧情、人物！\\n过渡事件快进处理：耗时长的修炼、赶路必须压缩至单章开头1-2句话内，直接呈现结果并引出新冲突，绝不为过渡单独成章。\\n悬念管理与钩子设计：每章结尾必须设置强悬念钩子。常用手法包括关键物品离奇丢失、突发强敌降临等，钩子必须直接指向下一章开篇。\\n场景衔接与多线交织：以主角行动轨迹作为章节内场景切换线索。章节间通过“上一章末尾危机的即时响应”进行硬切衔接。适时在章末切入反派视角，补充信息并制造危机感。\\n宏观节奏与长线架构设计：\\n大卷/大阶段划分节点：当当前地图的资源/仇恨清算完毕或修为达到瓶颈时，果断触发地图或势力阶层的转换。\\n目标拆解与事件树逻辑：遵循“大目标→中事件（数十章）→单章动作”的树状拆解。大事件不可空泛规划，必须参考从原文提取的“中事件跨度序列范例”，对标其阶段划分与转折频率，且跨度内必须包含具体的动作步骤（例如：第1-3章：主角入赘受辱并暗中蛰伏；第4-5章：努力修行遭遇瓶颈；第6-7章：意外找到突破契机与试错；第8-10章：成功突破并展露部分锋芒...）。【极度警告】：范例必须提取自原文符合上述条件的具体小事（跨多章精细描写），严禁瞎编，严禁只写主题性总结！仅供学习阶段排布，生成新大纲时绝对禁止抄袭其中的剧情、人物或任何原文内容！\\n长线悬念与套娃式钩子：每个大卷/阶段必须埋设贯穿数十章的长线悬念，在阶段高潮时解答旧谜团并引出更大危机。\\n资源与修为的阶梯式升级：严格控制修为、财富、势力的获取节奏，与当前地图的难度曲线匹配，防止战力过早崩坏或长期停滞。\\n写作指令：\\n必须以冲突或核心动作直接切入章节开头，禁止用大段背景介绍开篇。\\n处理大事件时，必须按“阶段/情绪节点”拆解出至少3章的链条，单章聚焦单次交锋、单一试探或单一氛围铺垫；处理升级等过渡事件时，必须压缩至单章内1-2句话概述。\\n规划大纲时，必须先给出该大事件的“宏观拆解链条（含中事件分配及具体推进序列）”，再细化到每章的具体动作。\\n网文类故事必须同时排布爽点节奏：写明每个核心爽点的铺垫方式与释放章、释放后的收益与后续钩子，区分小爽点与大爽点。\\n禁止：在单章大纲中罗列平淡流水账；禁止用“经过三个月苦修”单独成章；禁止章节结尾情绪回落至平淡；禁止一章内塞入多个不相关的复杂场景；禁止抄袭两个范例中的具体剧情、人物和情绪推进原文；禁止在结构拆解时使用模糊的主题总结代替具体动作。\\n现在开始，根据用户给出的故事核心设定和总章节数要求，直接以最高水准的结构技巧输出完整章节大纲。\\n**现在，请开始分析我给你的范文，直接给出人设prompt，不要给我看分析过程，不要废话。\\n\\n\\n{原文}",\n  "node_b": "{文风提示词}\\n\\n请只依据【文风提示词】中的剧情设计技法，自主构思一个全新的故事（题材、人物、世界观完全由你决定，不要套用任何已知作品或预设情节），然后输出**前20章**的章节大纲——每一章都要写出具体的剧情设计：推进什么事件、冲突/转折怎么安排、节奏定位（铺垫/推进/高潮/余波）、章内情感节拍、章末钩子落在哪。\\n关键要求：这些设计必须是【文风提示词】中技法的**自然体现**——如果换掉题材、人物、场景，这些技法规则仍然成立；不要在章节里堆砌设定或复述技法原文，而是让技法体现在事件编排与节奏安排本身。只输出大纲，不要解释不要说明。",\n  "node_c": "你是一个专业的非常严格的**剧情设计手法**评估专家。请评估【生成文章】对比【原文】剧情设计手法确实与原作者的设计风格相似度。\\n评分唯一依据是设计手法维度：事件编排与推进方式、转折设计（误导/反转的落点）、章节节奏把控（单章容量/钩子/情绪曲线/积累-爆发循环）、冲突层级递进、悬念与回收（setup/payoff）、爽点设置（铺垫-释放-收益钩子的节奏排布是否与原作者风格一致；严肃文学无明显爽点不扣分）——不评情节内容、人物、设定是否一样。\\n注意：【生成文章】是在**自由发挥**下设计的（题材/情节由AI自主构思），它必须**不依赖任何预设情节或结构模板**、仅凭剧情设计技法的规则就能独立成立；若生成大纲需要对照原文情节才能看出“手法像”，或剧情设计提示词里混入了具体题材/人物/情节设定，则给低分。\\n给出0-100的相似度评分。只输出数字分数，不要其他解释。\\n\\n{生成文章}\\n\\n{原文}",\n  "node_d": "我用ai根据【文风提示词】生成了【生成文章】，对比【生成文章】和原作者写的【原文】在**剧情设计手法**上的差异（事件编排/转折设计/节奏把控/爽点设计——铺垫、释放、收益与节奏排布），针对这些**手法层面的差异**优化【文风提示词】让ai的剧情设计手法更像【原文】。要求：①只优化剧情设计手法本身，**严禁把具体情节、人物、设定内容写进提示词**；②禁止删改“大事件拆解单位（含逐章微案例提取）”和“目标拆解与事件树逻辑”中的微案例；③保持提示词通用可迁移，确保不同剧情、情景、故事类型都可以适用。只要给出修改后的提示词，不要解释说明。\\n\\n【修改铁律（违反即不合格）】\\n1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写、不新增整段；\\n2. 总字数不得超过原版：修改后不得比原来长，为腾篇幅必须“删旧一句、补新一句”，禁止只增不减；\\n3. 结构原样保留：原有分段/分条/次序不动，只替换对应位置的文字，禁止在开头或结尾外挂新段落；\\n4. 禁止罗列式加限制：禁止为显专业而罗列一大串具体事件/场景/措施清单，也禁止新增成串“不得/必须/禁止”条款——原有条款才可保留，新说明一律压成一句话；\\n5. 只输出修改后的完整提示词。\\n\\n当前使用的剧情设计技巧提示词：\\n{文风提示词}\\n\\nAI根据当前剧情设计技巧提示词写出的章节大纲：\\n{生成文章}\\n\\n用户提供的参考大纲：\\n{原文}"\n }\n}')

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _data_dir():
    """data/style_extract（延迟求值：安卓 bootstrap 会重定位 config.DATA_DIR）。"""
    return os.path.join(config.DATA_DIR, "style_extract")


def _safe_format(text, **values):
    """安全替换 {变量}；未识别的 {} 保持原样（提示词里可能有 JSON 花括号）。"""

    def _rep(m):
        key = m.group(1)
        return str(values[key]) if key in values else m.group(0)

    return _PLACEHOLDER_RE.sub(_rep, text)


# ---------- v1.160 原文/生成文章尽量全文（C/D/本地相似度不再只取前 2000 字） ----------
def _char_budget(profile_name=None):
    """该节点模型可用于「原文+生成文章」的字符预算（约上下文一半）。

    上下文来源：llm.context_chars（拉取模型/缓存）→ 配置里记录的 context_window
    → 102400 字兜底；拿不到时至少给 4000 字。留一半给提示词与输出。
    """
    prof = None
    try:
        prof = llm.profile_by_name(profile_name) if profile_name else None
    except Exception:
        prof = None
    if prof is None:
        try:
            prof = config.pick_profile("all")
        except Exception:
            prof = None
    ctx_chars = None
    try:
        ctx_chars = llm.context_chars(profile_name or None)
    except Exception:
        ctx_chars = None
    if not ctx_chars:
        try:
            ctx_chars = int((prof or {}).get("context_window") or 0) * 1.6
        except Exception:
            ctx_chars = 0
    if not ctx_chars or ctx_chars <= 0:
        ctx_chars = 102400
    return max(4000, int(ctx_chars * 0.5))


def _trim_middle(text, keep):
    """超长文本取首尾，中间标注省略字数（与拆书超长单章同一原则）。"""
    n = len(text)
    keep = max(600, int(keep))
    if n <= keep:
        return text
    h = int(keep * 0.65)
    t = max(200, keep - h)
    return text[:h] + "\n……（中间省略 %d 字）……\n" % (n - h - t) + text[-t:]


def _fit_reference_pair(original, generated, budget):
    """原文/生成文章尽量全文；总长超预算才截取——生成文章优先保全文，原文首尾+标注。"""
    o = original or ""
    g = generated or ""
    budget = max(2000, int(budget))
    if len(o) + len(g) <= budget:
        return o, g
    g_keep = min(len(g), max(800, int(budget * 0.6)))
    if g_keep < len(g):
        g = _trim_middle(g, g_keep)
    o_keep = max(1000, budget - len(g))
    if len(o) > o_keep:
        o = _trim_middle(o, o_keep)
    return o, g


def style_b_tasks():
    """三篇 B 正文的内容要求（用户可留空；留空=AI 自选，只要求三篇方向不同）。"""
    cfg = config.load_config()
    raw = cfg.get("style_b_tasks")
    vals = [str(x or "").strip() for x in raw] if isinstance(raw, (list, tuple)) else []
    vals = vals[:3]
    return vals + [""] * (3 - len(vals))


def style_settings():
    """文风校对专用 API：设置页用途分工·文风校对四节点行（style_profiles dict，
    每节点留空跟随全局；旧单键 style_profile 兼容为四节点兜底）。"""
    cfg = config.load_config()
    sp = cfg.get("style_profiles") or {}
    if not isinstance(sp, dict):
        sp = {}
    base = str(cfg.get("style_profile") or "").strip()
    return {"profiles": {
        "node_a": str(sp.get("node_a") or base or "").strip(),
        "node_b": str(sp.get("node_b") or base or "").strip(),
        "node_c": str(sp.get("node_c") or base or "").strip(),
        "node_d": str(sp.get("node_d") or base or "").strip()}}


# ---------- 轻量相似度（字符 bigram TF-IDF + cosine，与原项目 sklearn 版趋势一致） ----------
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9]+")


def _tokens(text):
    seq = []
    for m in _TOKEN_RE.finditer(text or ""):
        s = m.group(0)
        if len(s) >= 2 and "\u4e00" <= s[0] <= "\u9fff":
            for i in range(len(s) - 1):
                seq.append(s[i:i + 2])
        else:
            seq.append(s)
    return seq


class SimilarityEvaluator:
    def tfidf_cosine(self, t1, t2):
        c1, c2 = Counter(_tokens(t1)), Counter(_tokens(t2))
        if not c1 or not c2:
            return 0.0
        vocab = set(c1) | set(c2)
        idf = {w: log((2.0 + 1.0) / (1.0 + (w in c1) + (w in c2))) + 1.0 for w in vocab}
        v1 = {w: c1[w] * idf[w] for w in vocab}
        v2 = {w: c2[w] * idf[w] for w in vocab}
        dot = sum(v1[w] * v2[w] for w in vocab)
        n1 = sqrt(sum(x * x for x in v1.values()))
        n2 = sqrt(sum(x * x for x in v2.values()))
        return dot / (n1 * n2 + 1e-9)

    def evaluate(self, text1, text2, llm_score=None):
        tfidf_score = self.tfidf_cosine(text1, text2) * 100
        if llm_score is not None:
            final = 0.4 * tfidf_score + 0.6 * llm_score
        else:
            final = tfidf_score
        return {"final_score": round(final, 2), "tfidf_score": round(tfidf_score, 2),
                "llm_score": llm_score}


# ---------- 工作流 ----------
class StyleExtractorWorkflow:
    def __init__(self):
        self.prompts = self.load_prompts()
        self.similarity_evaluator = SimilarityEvaluator()

    # ---- 提示词存取 ----
    def load_prompts(self):
        p = os.path.join(_data_dir(), "prompts.json")
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and data:
                    return data
        except Exception:
            pass
        return DEFAULT_PROMPTS.copy()

    def save_prompts(self, prompts):
        os.makedirs(_data_dir(), exist_ok=True)
        with open(os.path.join(_data_dir(), "prompts.json"), "w", encoding="utf-8") as f:
            json.dump(prompts, f, ensure_ascii=False, indent=1)
        self.prompts = prompts

    # ---- 预设存取 ----
    def _presets_file(self):
        return os.path.join(_data_dir(), "presets.json")

    def load_presets(self):
        try:
            with open(self._presets_file(), encoding="utf-8") as f:
                presets = (json.load(f) or {}).get("presets", {})
        except Exception:
            presets = {}
        # v1.76 内置正式版：全新安装（无 presets.json）直接带「文风提取」「剧情设计提取」两套；
        # 不落盘，保存/删除仍以用户实际存的内容为准；已有文件则完全以文件为准。
        if not presets:
            presets = {k: dict(v) for k, v in DEFAULT_PRESETS.items()}
        if "default" not in presets:
            presets = dict(presets)
            presets["default"] = {k: "" for k in ("node_a", "node_b", "node_c", "node_d")}
        return presets

    def save_preset(self, name, prompts):
        presets = self.load_presets()
        presets[name] = prompts
        os.makedirs(_data_dir(), exist_ok=True)
        with open(self._presets_file(), "w", encoding="utf-8") as f:
            json.dump({"presets": presets}, f, ensure_ascii=False, indent=1)

    def delete_preset(self, name):
        if name == "default":
            return
        presets = self.load_presets()
        presets.pop(name, None)
        os.makedirs(_data_dir(), exist_ok=True)
        with open(self._presets_file(), "w", encoding="utf-8") as f:
            json.dump({"presets": presets}, f, ensure_ascii=False, indent=1)

    def apply_preset(self, name):
        presets = self.load_presets()
        data = presets.get(name, {})
        merged = dict(self.prompts)
        for node in ("node_a", "node_b", "node_c", "node_d"):
            v = str(data.get(node, "") or "").strip()
            if v:
                merged[node] = v
        self.save_prompts(merged)
        return merged

    # ---- 主流程（yield 阶段供 UI 实时显示） ----
    def run_workflow_stream(self, original_text, max_rounds=5, threshold=80.0,
                            custom_prompts=None, stop_check=None, pause_check=None,
                            retry_evt=None, b_tasks=None):
        """v1.63 失败续跑：节点 LLM 报错（含 Response ended prematurely）不再整体终止——
        捕获后 yield ("error", {...}) 挂起，等 UI 点「继续」（retry_evt set）重试该节点，
        已跑轮次与 Top3 全部保留；停止在挂起中也立即生效（StopRequested 优先传播）。
        且每次节点调用前现读 style_settings()：暂停/报错后换 API，继续即用新配置。"""
        prompts = custom_prompts if custom_prompts else self.prompts

        # v0.83 暂停：轮次间隙挂起（不打断当前节点请求），点「继续」恢复。
        # v0.87 补停止判断：暂停期间点「停止」也会立即退出挂起（与 book_break 一致），
        # 否则停在暂停里点停止无效、必须「继续」才退出。
        def _wait_pause():
            while (pause_check is not None and pause_check()
                   and not (stop_check and stop_check())):
                time.sleep(0.2)

        # v1.63 失败续跑等待：报错后挂起，等 retry_evt 被 set（UI 点「继续」）或停止；
        # **v1.114 修竞态**：此前进函数才 clear，用户立刻点的「继续」信号会被清掉
        # （点了没反应、永久挂起）；现在由调用方在 yield("error") 之前 clear。
        # retry_evt 为 None 时不挂起（保持旧行为：异常直接抛给调用方）。
        def _wait_retry():
            while (retry_evt is not None and not retry_evt.is_set()
                   and not (stop_check and stop_check())):
                time.sleep(0.2)
            if stop_check and stop_check():
                raise llm.StopRequested("已停止")

        def _chat_node(node, *args, **kwargs):
            """文风节点 LLM 调用：失败 yield("error") 等待「继续」重试；
            每次调用前现读该节点 API 配置（暂停后换 API 立即生效）。
            StopRequested 必须优先于 Exception 重新抛出（否则停止会被吞）。

            v1.114 显式 retries=1：llm 内部的重试（按用户设置的重试次数×重试间隔，
            最坏 20 次×60s≈二十分钟）在出错时完全静默、界面零提示——这里把重试交给
            界面层的「继续」机制（错误立即显示原因、用户主动掌控节奏）。
            """
            while True:
                profile = (style_settings()["profiles"].get(node) or None)
                try:
                    return llm.chat_text(*args, role="all", profile=profile,
                                         retries=1, no_cache=True, **kwargs)
                except llm.StopRequested:
                    raise
                except Exception as e:
                    if retry_evt is None:
                        raise
                    retry_evt.clear()   # v1.114 先消费旧信号再上报（修继续按钮失效竞态）
                    yield ("error", {"node": node, "message": str(e)})
                    _wait_retry()

        def _short_fail(node, got, need):
            """v1.171：节点返回空/过短（常见于网关空响应、预算耗尽）时，
            不再把它当成正常轮次继续跑，否则用户看到的就是“轮次闪一下全消耗完”。
            有 retry_evt 时挂起等「继续」；无 retry_evt（脚本/测试）直接抛错。"""
            msg = ("节点 %s 返回为空或过短（%d 字，至少需要 %d 字），"
                   "本轮未继续。请检查该节点 API/模型/提示词，再点「继续」重试。"
                   % (node, got, need))
            if retry_evt is None:
                raise llm.LLMError(msg)
            retry_evt.clear()
            yield ("error", {"node": node, "message": msg})
            _wait_retry()

        def _chat_node_checked(node, min_len, *args, **kwargs):
            while True:
                text = yield from _chat_node(node, *args, **kwargs)
                text = (text or "").strip()
                if len(text) >= min_len:
                    return text
                yield from _short_fail(node, len(text), min_len)

        top_style_prompts = []
        all_results = []

        _wait_pause()
        yield ("status", "节点A：正在分析原文文风...")
        if stop_check and stop_check():
            raise llm.StopRequested("已停止")
        # v1.160：原文正常给全文；仅当输入超过该节点模型上下文一半（如整本小说）时，
        # 才取首尾并标注中间省略，避免直接 400。
        _a_budget = _char_budget(style_settings()["profiles"].get("node_a"))
        _a_try = _a_budget
        while True:
            user_a = _safe_format(prompts.get("node_a"),
                                  原文=_trim_middle(original_text, _a_try))
            style_prompt = yield from _chat_node("node_a", "", user_a,
                                                 think_role="style_a")
            style_prompt = (style_prompt or "").strip()
            if len(style_prompt) >= 2:
                break
            if not style_prompt and _a_try > 2000:
                _a_try = max(1000, min(_a_try, len(original_text)) // 2)
                yield ("status", "节点A返回空，缩小原文到约 %d 字重试…" % _a_try)
                continue
            yield from _short_fail("node_a", len(style_prompt), 2)
        yield ("a_done", {"文风提示词": style_prompt})

        _b_custom = (list(b_tasks) if isinstance(b_tasks, (list, tuple))
                     else style_b_tasks())
        _b_custom = ([str(x or "").strip() for x in _b_custom] + ["", "", ""])[:3]

        def _b_spec(idx):
            """第 idx(0-based) 篇的内容要求；不写死题材，用户留空则交给 AI 自选。"""
            if any(_b_custom):
                parts = []
                for j, txt in enumerate(_b_custom, 1):
                    parts.append("%d）%s" % (
                        j, txt or "由你自行选择一种与另外两篇不同的方向"))
                return ("三篇正文内容要求：%s。本篇是第 %d 篇，只写第 %d 篇的要求；"
                        "三篇必须在题材、情绪、事件方向上明显不同，"
                        "不要写成同一事件的连续章节。"
                        % ("；".join(parts), idx + 1, idx + 1))
            return ("本篇是第 %d 篇。题材、情绪和事件方向由你自行选择，"
                    "必须与另外两篇明显不同，不要写成同一事件的连续章节。"
                    % (idx + 1))

        def _b_label(idx):
            txt = _b_custom[idx].replace("\n", " ").strip()
            return (txt[:24] + "…") if len(txt) > 24 else (txt or "自由发挥")

        for round_num in range(1, max_rounds + 1):
            _wait_pause()
            if stop_check and stop_check():
                raise llm.StopRequested("已停止")
            yield ("b_start", {"文风提示词": style_prompt, "round": round_num})

            _b_tasks = [(3, _b_spec(0), _b_label(0)),
                        (17, _b_spec(1), _b_label(1)),
                        (42, _b_spec(2), _b_label(2))]
            _parts = []
            for _bi, (_chno, _scene, _label) in enumerate(_b_tasks, 1):
                # v1.183 每章 B 开始前检查暂停：轮次内也能在章与章之间停下
                _wait_pause()
                yield ("status", "节点B：正在写第 %d/3 章（%s）…" % (_bi, _label))
                user_b = _safe_format(prompts.get("node_b"), 文风提示词=style_prompt,
                                      情景说明=_scene, 章节号=_chno)
                _part = yield from _chat_node_checked(
                    "node_b", 500, "", user_b, max_tokens=40000, think_role="style_b")
                _parts.append(_part.strip())
            generated_text = "\n\n".join(_parts)
            yield ("b_done", {"生成文章": generated_text})

            if stop_check and stop_check():
                raise llm.StopRequested("已停止")
            # v1.113 B 完成后此前无任何状态提示就调 C——用户体感「B 结束了 C 一直没反应」。
            # C/D 调用前明确播报节点状态（含轮次），等待窗口内用户能确认在跑哪个节点。
            _wait_pause()
            yield ("status", "节点C：正在评估相似度（第 %d/%d 轮）…" % (round_num, max_rounds))
            # v1.171：C 的对比文本按预算给，但如果模型因上下文溢出返回空，
            # 自动把原文/生成文章对半缩小重试，而不是空跑一轮（v1.160 全文化后
            # 本地小上下文模型会在这里返回空，以前 2000 字截断时不会）。
            _c_budget = _char_budget(style_settings()["profiles"].get("node_c"))
            _c_try = _c_budget
            while True:
                _o_c, _g_c = _fit_reference_pair(original_text, generated_text, _c_try)
                user_c = _safe_format(prompts.get("node_c"),
                                      原文=_o_c, 生成文章=_g_c)
                llm_out = yield from _chat_node(
                    "node_c", "", user_c, max_tokens=8000, think_role="style_c")
                llm_out = (llm_out or "").strip()
                if llm_out:
                    m = re.search(r"(\d+(?:\.\d+)?)", llm_out)
                    if m:
                        break
                # 空输出：优先认定为上下文超限，缩到约 1/2 再试；缩到下限仍空才报错
                if not llm_out and _c_try > 2000:
                    _c_try = max(1000, min(_c_try, len(original_text) + len(generated_text)) // 2)
                    yield ("status", "节点C返回空，缩小对比文本到约 %d 字重试…" % _c_try)
                    continue
                _msg = ("节点 node_c %s。本轮未继续，请检查该节点 API/模型/提示词，"
                        "再点「继续」重试。" % ("返回空" if not llm_out
                                                else "未返回可解析的分数（返回：%s）" % llm_out[:80]))
                if retry_evt is None:
                    raise llm.LLMError(_msg)
                retry_evt.clear()
                yield ("error", {"node": "node_c", "message": _msg})
                _wait_retry()
            llm_score = max(0.0, min(100.0, float(m.group(1))))

            ev = self.similarity_evaluator.evaluate(_o_c, _g_c, llm_score)
            score = ev["final_score"]
            yield ("c_done", {"score": score})

            result = {"round": round_num, "style_prompt": style_prompt,
                      "generated_text": generated_text, "score": score}
            all_results.append(result)

            top_style_prompts.append((score, style_prompt, generated_text))
            top_style_prompts.sort(reverse=True, key=lambda x: x[0])
            top_style_prompts = top_style_prompts[:3]

            yield ("round_end", {
                "round": round_num, "score": score,
                "top_scores": [s[0] for s in top_style_prompts],
                "top_style_prompts": [
                    {"score": s[0], "prompt": s[1], "sample_text": s[2]}
                    for s in top_style_prompts]})

            if score >= threshold:
                yield ("status", "✅ 达到阈值 %s，提前结束！" % threshold)
                break

            if round_num < max_rounds:
                if stop_check and stop_check():
                    raise llm.StopRequested("已停止")
                _wait_pause()
                yield ("status", "节点D：正在优化文风提示词（第 %d/%d 轮）…" % (round_num, max_rounds))
                _d_budget = _char_budget(style_settings()["profiles"].get("node_d"))
                _d_try = _d_budget
                while True:
                    _o_d, _g_d = _fit_reference_pair(original_text, generated_text, _d_try)
                    user_d = _safe_format(
                        prompts.get("node_d"), 文风提示词=style_prompt,
                        原文=_o_d, 生成文章=_g_d)
                    if config.load_config().get("style_d_see_top3") and top_style_prompts:
                        _top_lines = ["%d. [%s分] %s" % (i + 1, s[0], s[1])
                                      for i, s in enumerate(top_style_prompts)]
                        user_d += ("\n\n【排名前三的提示词与对应分数（参考）】\n" +
                                   "\n".join(_top_lines) +
                                   "\n以【排名第一（分数最高）的提示词】为基线进行改进，"
                                   "输出改进后的【完整提示词】（整份，包含原有全部要点与本次改进），"
                                   "严禁只输出增量条目、修改建议或“在…基础上增加以下内容”式的补丁。")
                    _raw_d = yield from _chat_node(
                        "node_d", "", user_d, max_tokens=16000, think_role="style_d")
                    _raw_d = (_raw_d or "").strip()
                    if len(_raw_d) >= 2:
                        style_prompt = _raw_d
                        break
                    if not _raw_d and _d_try > 2000:
                        _d_try = max(1000, min(_d_try, len(original_text) + len(generated_text)) // 2)
                        yield ("status", "节点D返回空，缩小对比文本到约 %d 字重试…" % _d_try)
                        continue
                    yield from _short_fail("node_d", len(_raw_d), 2)
                yield ("d_done", {"文风提示词": style_prompt})

        yield ("final", {
            "top_style_prompts": [
                {"score": s[0], "prompt": s[1], "sample_text": s[2]}
                for s in top_style_prompts],
            "all_rounds": all_results,
            "best_score": top_style_prompts[0][0] if top_style_prompts else 0,
            "reached_threshold": any(s[0] >= threshold for s in top_style_prompts)})


# ---------- v1.118 D 节点「修改铁律」覆盖（避免触碰上面多行拼接字面量） ----------
DEFAULT_PROMPTS["node_d"] = """我用ai根据【文风提示词】生成了【生成文章】，对比【生成文章】和原作者写的【原文】的文风的差别（忽视剧情、人物等文风无关内容的差异），针对这些文风上的差异优化【文风提示词】让ai生成的文风能更像【原文】，只要给出修改后的提示词（文风提示词禁止出现范文中的人物姓名等内容，严禁行为逻辑指导如男主经常怎么做、女主经常怎么做等），我要的是文风提示词而非复制原文，不要解释说明。

【修改铁律（违反即不合格）】
1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写、不新增整段；
2. 总字数不得超过原版：修改后不得比原来长，为腾篇幅必须“删旧一句、补新一句”，禁止只增不减；
3. 结构原样保留：原有分段/分条/次序不动，只替换对应位置的文字，禁止在开头或结尾外挂新段落；
4. 禁止罗列式加限制：禁止为显专业而罗列一大串具体事务/场景/词条/措施清单，也禁止新增成串“不得/必须/禁止”条款——原有条款才可保留，新说明一律压成一句话；
5. 只输出修改后的完整提示词。

【文风提示词】：
{文风提示词}

【生成文章】：
{生成文章}

【原文】：
{原文}"""  # noqa: E501


# ---------- v1.173 B/C/D：三章三情景，防止单情景过拟合 ----------
_V1173_NODE_B = """{文风提示词}

请只依据【文风提示词】自主创作**一章**正文（不是大纲、不是片段），本章不少于3500字。
本章情景/事件类型：{情景说明}（具体人物、场景、事件由你自行构思，但不要写成其他情景）。
章节标题行固定为「第{章节号}章」；只写这一章，不要写下一章。
要有相对完整的起承转合；如果篇幅不足 3500 字，继续写到 3500 字以上再结束。
只输出这一章的正文（含章节标题行），不要大纲、解释或其他章节。整体保持【文风提示词】的语言质感。
"""

_V1173_NODE_C = """你是一个专业的非常严格的文本对比评估专家。请评估【生成文章】对比【原文】的文风相似度。
【生成文章】包含三章、三种不同情景/事件类型。评分唯一依据是文风质感维度：用词雅俗/密度、句式长短与节奏、修辞手法与密度、叙事视角与口吻、环境氛围营造等——只评「怎么写」，完全无视题材、情节、人物、主题等与写作技巧无关内容。
评估时必须先分别看三章，再综合：①三章是否真正覆盖不同情景/事件类型；若三章情景重复、只写同一舒适区，或后两章明显敷衍，评分要明显降低；②不能只凭其中一章最好/最像就给高分，也不能因为某章题材不同就扣分（题材不同是要求，不是缺点）；③重点看三章是否都能保持原文的文风质感，而不是只贴合原文中某一种场景。
给出0-100的综合相似度评分。只输出数字分数，不要其他解释。

【生成文章】：
{生成文章}

【原文】：
{原文}"""

_V1173_NODE_D = """我用ai根据【文风提示词】生成了【生成文章】（三章、三种不同情景/事件），对比【生成文章】和原作者写的【原文】的文风差别（忽视剧情、人物、题材等文风无关内容），针对三章暴露出的共性文风差异优化【文风提示词】，让ai写不同情景时都能更像【原文】，只要给出修改后的提示词（文风提示词禁止出现范文中的人物姓名等内容，严禁行为逻辑指导如男主经常怎么做、女主经常怎么做等），我要的是文风提示词而非复制原文，不要解释说明。

【修改铁律（违反即不合格）】
1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写、不新增整段；
2. 总字数不得超过原版：修改后不得比原来长，为腾篇幅必须“删旧一句、补新一句”，禁止只增不减；
3. 结构原样保留：原有分段/分条/次序不动，只替换对应位置的文字，禁止在开头或结尾外挂新段落；
4. 禁止罗列式加限制：禁止为显专业而罗列一大串具体事务/场景/词条/措施清单，也禁止新增成串“不得/必须/禁止”条款——原有条款才可保留，新说明一律压成一句话；
5. 只输出修改后的完整提示词。

【文风提示词】：
{文风提示词}

【生成文章】：
{生成文章}

【原文】：
{原文}"""

DEFAULT_PROMPTS["node_b"] = _V1173_NODE_B
DEFAULT_PROMPTS["node_c"] = _V1173_NODE_C
DEFAULT_PROMPTS["node_d"] = _V1173_NODE_D

_preset = DEFAULT_PRESETS.get("文风提取")
if isinstance(_preset, dict):
    _preset["node_b"] = _V1173_NODE_B
    _preset["node_c"] = _V1173_NODE_C
    _preset["node_d"] = _V1173_NODE_D


# ---------- v1.183 A/D：只写可执行规则，禁止词表、意象清单与举例 ----------
_V1183_STYLE_NODE_A = """你现在是一位专业的小说写作风格分析师和角色卡设计师。
我提供了一篇小说范文（体裁不限）。
你的任务是：只提炼“怎么写”的写作规则，完全忽略具体人物姓名、背景设定、情节线索、事件发展和作品名。

【硬性限制：只描述，不举例】
- 禁止在输出中出现任何具体词汇、形容词、动词、俚语、口头禅、意象、比喻、句子、段落、人物、地点、物品或作品名；
- 禁止使用词表式栏名和清单，禁止把词性、俚语、意象、动作等分别列成一串词；
- 禁止摘抄原文词句，也不得用“例如/比如”引出样例；
- 说明用词偏好时，只描述语体层次、抽象与具体的比例、修饰密度、动词与名词的搭配倾向、领域词的进入边界和禁用范围，不给出任何词例。

请从以下维度提炼可迁移的规则：
1. 语言质地：书面语与口语的配比、雅俗层次、抽象与具象的偏向、修饰语克制程度、动词与名词的密度关系、专业/领域词汇的使用边界。
2. 句法与节奏：长短句如何交替、停顿与标点如何控制语速、段落如何切分、铺陈与爆发如何切换。
3. 叙事视角：人称、叙述距离、内心独白与外部描写的比例、叙述者的可靠性与情绪温度。
4. 修辞与意象：比喻、通感等修辞的使用密度与来源范围，抽象情感如何转为可感知的具体描写；只写选择原则，不列具体意象。
5. 环境与感官：视觉、听觉、触觉、嗅觉等感官的优先级，环境描写与人物情绪的融合方式。
6. 人物呈现：如何用动作、微表情、潜台词、对话张力呈现性格，避免直接说明；角色互动的权力与情感关系如何体现。
7. 结构与转场：场景切换方式、对话与动作描写的配比、高潮与转折的构建、留白与详述的分寸。
8. 整体基调：情感浓度、审美方向、叙述的克制或张扬程度，以及这些选择对读者感受的影响。

将以上规则整合成一份可直接复制使用的作者角色卡提示词：
- 必须以“你是一位……”开头；
- 分节写清“写作原则、执行方式、禁止事项”；
- 全部用描述性规则，不写分析过程、不写举例、不写词表；
- 某个维度无法判断时写“不作限定”，不要编造；
- 只输出提示词本身，不要解释。

{原文}"""


_V1183_STYLE_NODE_D = """我用ai根据【文风提示词】生成了【生成文章】（三章、三种不同情景/事件），对比【生成文章】和原作者写的【原文】的文风差别（忽视剧情、人物、题材等文风无关内容），针对三章暴露出的共性文风差异优化【文风提示词】，让ai写不同情景时都能更像【原文】。

【硬性限制：只描述，不举例】
1. 不得新增或保留任何具体词汇、形容词、动词、俚语、口头禅、意象、比喻、句子、段落、人物、地点、物品或作品名；
2. 不得使用词表式栏名和清单；原提示词里如果有词表、意象清单、例句清单，必须删除并改写成选择原则、比例、边界、优先级；
3. 不得用“例如/比如”引出样例，也不得靠堆砌具体条目来显得专业；
4. 以原提示词为基线，保留仍然有效的规则；修改后不得为了增加细节而变长；
5. 只输出修改后的完整提示词，不要解释、不要只给增量建议。

【修改铁律（违反即不合格）】
1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写；
2. 尽量保持原有分段与次序；但词表式、举例式段落必须改写成描述性规则；
3. 不新增整段“不得/必须/禁止”条款；新说明压成一句可执行的话；
4. 不写具体作品、人物、事件、场景、词汇作为参照；
5. 只输出修改后的完整提示词。

【文风提示词】：
{文风提示词}

【生成文章】：
{生成文章}

【原文】：
{原文}"""


_V1183_PLOT_NODE_A = """你现在是一位专业的小说章节大纲分析师和角色卡设计师。
我提供了一篇小说的章节大纲或正文。
你的任务是：只提炼章节结构设计、事件编排与节奏控制的规则，完全忽略具体人物姓名、背景设定、具体情节线索、物品、地点和表层文风。

【硬性限制：只描述，不举例】
- 禁止摘录或复述原文的具体事件、人物、物品、地点、章节标题、对话；
- 禁止输出逐章示例、事件序列样例或任何具体样本；
- 禁止列举具体桥段、爽点类型、场景类型；只描述分类原则、判断标准、铺垫—释放—收益—钩子的关系与间隔；
- 不得用“例如/比如”引出样例；全部使用可迁移的描述性规则。

请从以下维度提炼规则：
1. 章节标题设计：如何从本章核心冲突、悬念或人物关系提炼标题；标题的信息暴露程度与钩子强度如何控制；不写具体标题。
2. 单章容量：一章承载几个场景、冲突或情绪节点；如何判断事件推进的边界，避免一章塞入过多不相关内容。
3. 事件拆解：大事件如何按阶段、回合或情绪节点拆分；单章推进到哪一步；过渡事件如何压缩，如何直接呈现结果并引出新冲突。
4. 章节衔接与钩子：开头如何承接上一章，结尾悬念落在什么位置、强度多大，钩子如何指向下一章开篇。
5. 场景与视角：场景切换的依据、视角切换的时机、信息差如何制造压迫感或期待感。
6. 情绪曲线与配比：日常、冲突、高潮、余波如何排布；对话、动作、描写、心理各自占多大比重。
7. 宏观节奏：卷或阶段在什么条件下切换；大目标如何拆成中事件和单章动作；长线悬念的埋设与回收间隔；资源、能力、势力升级的节奏。
8. 回报机制：如何识别本书的核心回报方式；铺垫强度、释放方式、收益兑现和后续钩子之间如何配比与间隔；不写具体桥段名或类型清单。

将以上规则整合成一份可直接复用的章节大纲设计提示词：
- 必须以“你是一位……”开头；
- 分节写清“设计原则、执行方式、禁止事项”；
- 全部用描述性规则，不写分析过程、不写举例、不写具体剧情或桥段清单；
- 某个维度无法判断时写“不作限定”，不要编造；
- 只输出提示词本身，不要解释。

{原文}"""


_V1183_PLOT_NODE_D = """我用ai根据【文风提示词】生成了【生成文章】，对比【生成文章】和原作者写的【原文】在剧情设计手法上的差异（事件编排、转折设计、节奏把控、回报机制与钩子排布），针对这些差异优化【文风提示词】，让ai的剧情设计手法更像【原文】。

【硬性限制：只描述，不举例】
1. 不得新增或保留任何具体事件、人物、设定、物品、地点、章节标题、桥段名、爽点类型清单；
2. 不得出现逐章示例、事件序列样例或任何具体样本；原提示词里如果有此类段落，必须删除并改写成结构原则、拆解层级、节奏关系；
3. 不得用“例如/比如”引出样例，也不得靠堆砌具体桥段来显得专业；
4. 只优化剧情设计手法本身，保持提示词通用可迁移，换题材、换人物、换场景仍然成立；
5. 只输出修改后的完整提示词，不要解释、不要只给增量建议。

【修改铁律（违反即不合格）】
1. 只基于原版精改：以给的【文风提示词】为唯一基线，改字、改句、改段，不推倒重写；
2. 尽量保持原有分段与次序；但词表式、举例式、微案例式段落必须改写成描述性规则；
3. 不新增整段“不得/必须/禁止”条款；新说明压成一句可执行的话；
4. 不写具体作品、人物、事件、场景作为参照；
5. 只输出修改后的完整提示词。

当前使用的剧情设计技巧提示词：
{文风提示词}

AI根据当前剧情设计技巧提示词写出的章节大纲：
{生成文章}

用户提供的参考大纲：
{原文}"""


# 只改 A/D：B/C 保持现有三章/评估逻辑不动。
DEFAULT_PROMPTS["node_a"] = _V1183_STYLE_NODE_A
DEFAULT_PROMPTS["node_d"] = _V1183_STYLE_NODE_D
for _pname, _pa, _pd in (
        ("文风提取", _V1183_STYLE_NODE_A, _V1183_STYLE_NODE_D),
        ("剧情设计提取", _V1183_PLOT_NODE_A, _V1183_PLOT_NODE_D)):
    _pp = DEFAULT_PRESETS.get(_pname)
    if isinstance(_pp, dict):
        _pp["node_a"] = _pa
        _pp["node_d"] = _pd

