from __future__ import annotations

from dataclasses import dataclass, field

from writeprd.models import GenerationMode, RootSectionSpec, TaskStatus, WorkflowStage


@dataclass(frozen=True)
class StageDefinition:
    stage: WorkflowStage
    execution_status: TaskStatus
    artifact_filename: str
    waiting_status: TaskStatus | None
    next_execution_status: TaskStatus | None
    tradeoff_done_status: TaskStatus | None
    qc_done_status: TaskStatus | None
    generation_mode: GenerationMode = GenerationMode.SINGLE_PASS
    prompt_name: str | None = None
    overview_prompt_name: str | None = None
    framework_root_prompt_name: str | None = None
    framework_child_prompt_name: str | None = None
    content_prompt_name: str | None = None
    suggested_root_sections: list[RootSectionSpec] = field(default_factory=list)
    required_root_sections: list[str] = field(default_factory=list)


def root_section(heading: str, goal: str, *must_cover: str) -> RootSectionSpec:
    return RootSectionSpec(heading=heading, goal=goal, must_cover=list(must_cover))


STAGE_DEFINITIONS = {
    WorkflowStage.REQUIREMENT_UNDERSTANDING: StageDefinition(
        stage=WorkflowStage.REQUIREMENT_UNDERSTANDING,
        execution_status=TaskStatus.UNDERSTANDING_REQUIREMENT,
        artifact_filename="01_需求理解.md",
        prompt_name="requirement_understanding.system.md",
        waiting_status=None,
        next_execution_status=TaskStatus.DESIGNING_SOLUTION,
        tradeoff_done_status=None,
        qc_done_status=None,
    ),
    WorkflowStage.SOLUTION_DESIGN: StageDefinition(
        stage=WorkflowStage.SOLUTION_DESIGN,
        execution_status=TaskStatus.DESIGNING_SOLUTION,
        artifact_filename="02_方案设计.md",
        waiting_status=TaskStatus.WAITING_CONFIRM_SOLUTION,
        next_execution_status=TaskStatus.DESIGNING_ROADMAP,
        tradeoff_done_status=TaskStatus.SOLUTION_TRADEOFF_DONE,
        qc_done_status=TaskStatus.SOLUTION_QC_DONE,
        generation_mode=GenerationMode.RECURSIVE_SECTION,
        overview_prompt_name="solution_design.overview.system.md",
        framework_root_prompt_name="solution_design.framework_root.system.md",
        framework_child_prompt_name="solution_design.framework_child.system.md",
        content_prompt_name="solution_design.content.system.md",
        suggested_root_sections=[
            root_section("方案概述", "说明方案目标、适用范围和整体思路", "方案目标", "适用范围", "整体思路"),
            root_section("架构设计", "描述整体架构、分层与关键边界", "系统架构", "分层设计", "关键边界"),
            root_section("关键组件", "说明核心组件及职责划分", "核心组件", "职责分工", "交互关系"),
            root_section("核心流程", "说明关键业务与技术流程", "核心流程", "主链路", "关键步骤"),
            root_section("技术选型与权衡", "说明关键技术方案与取舍理由", "技术选型", "方案权衡", "选型理由"),
            root_section("推荐方案总结", "总结推荐方案与落地建议", "推荐方案", "落地建议"),
            root_section("风险与应对", "识别主要风险并给出应对策略", "主要风险", "应对策略"),
        ],
        required_root_sections=["方案概述", "架构设计", "风险与应对"],
    ),
    WorkflowStage.ROADMAP_DESIGN: StageDefinition(
        stage=WorkflowStage.ROADMAP_DESIGN,
        execution_status=TaskStatus.DESIGNING_ROADMAP,
        artifact_filename="03_roadmap设计.md",
        waiting_status=TaskStatus.WAITING_CONFIRM_ROADMAP,
        next_execution_status=TaskStatus.SPLITTING_MODULES,
        tradeoff_done_status=TaskStatus.ROADMAP_TRADEOFF_DONE,
        qc_done_status=TaskStatus.ROADMAP_QC_DONE,
        generation_mode=GenerationMode.RECURSIVE_SECTION,
        overview_prompt_name="roadmap_design.overview.system.md",
        framework_root_prompt_name="roadmap_design.framework_root.system.md",
        framework_child_prompt_name="roadmap_design.framework_child.system.md",
        content_prompt_name="roadmap_design.content.system.md",
        suggested_root_sections=[
            root_section("Roadmap 总览", "总结整体阶段划分与目标", "阶段划分", "总体目标"),
            root_section("各阶段详细设计", "展开各阶段的重点任务与产出", "阶段任务", "阶段产出"),
            root_section("阶段间依赖关系", "说明阶段之间的依赖与前后置关系", "依赖关系", "前后置条件"),
            root_section("MVP 定义", "明确 MVP 范围与验收边界", "MVP 范围", "验收边界"),
            root_section("延后项", "列出暂不纳入当前版本的内容", "延后项", "延后原因"),
            root_section("风险与缓解", "识别执行风险并给出缓解策略", "执行风险", "缓解策略"),
        ],
        required_root_sections=["Roadmap 总览", "MVP 定义"],
    ),
    WorkflowStage.MODULE_SPLIT: StageDefinition(
        stage=WorkflowStage.MODULE_SPLIT,
        execution_status=TaskStatus.SPLITTING_MODULES,
        artifact_filename="04_模块拆分.md",
        waiting_status=TaskStatus.WAITING_CONFIRM_MODULES,
        next_execution_status=TaskStatus.WRITING_MODULE_FUNCTIONS,
        tradeoff_done_status=TaskStatus.MODULES_TRADEOFF_DONE,
        qc_done_status=TaskStatus.MODULES_QC_DONE,
        generation_mode=GenerationMode.RECURSIVE_SECTION,
        overview_prompt_name="module_split.overview.system.md",
        framework_root_prompt_name="module_split.framework_root.system.md",
        framework_child_prompt_name="module_split.framework_child.system.md",
        content_prompt_name="module_split.content.system.md",
        suggested_root_sections=[
            root_section("模块总览", "总结模块划分方案与设计原则", "模块划分", "设计原则"),
            root_section("模块详细设计", "说明各模块职责与边界", "模块职责", "边界定义"),
            root_section("依赖关系", "说明模块之间的依赖和调用关系", "模块依赖", "调用关系"),
            root_section("优先级排序", "说明开发优先级与排序依据", "开发优先级", "排序依据"),
            root_section("并行与串行", "说明哪些模块可并行，哪些需要串行推进", "并行开发", "串行依赖"),
            root_section("风险", "识别拆分方案带来的主要风险", "拆分风险", "应对策略"),
        ],
        required_root_sections=["模块总览", "模块详细设计", "依赖关系"],
    ),
    WorkflowStage.MODULE_FUNCTION: StageDefinition(
        stage=WorkflowStage.MODULE_FUNCTION,
        execution_status=TaskStatus.WRITING_MODULE_FUNCTIONS,
        artifact_filename="05_模块功能撰写.md",
        waiting_status=TaskStatus.WAITING_CONFIRM_FUNCTIONS,
        next_execution_status=TaskStatus.GENERATING_PRD,
        tradeoff_done_status=TaskStatus.FUNCTIONS_TRADEOFF_DONE,
        qc_done_status=TaskStatus.FUNCTIONS_QC_DONE,
        generation_mode=GenerationMode.RECURSIVE_SECTION,
        overview_prompt_name="module_function.overview.system.md",
        framework_root_prompt_name="module_function.framework_root.system.md",
        framework_child_prompt_name="module_function.framework_child.system.md",
        content_prompt_name="module_function.content.system.md",
        suggested_root_sections=[
            root_section("模块名称与目标", "说明模块定位与目标", "模块定位", "模块目标"),
            root_section("功能点清单", "列出模块功能点与范围", "功能点", "范围定义"),
            root_section("核心处理逻辑", "说明模块内部关键处理逻辑", "处理逻辑", "关键规则"),
            root_section("状态变化", "说明状态流转与触发条件", "状态流转", "触发条件"),
            root_section("接口定义", "说明输入输出与接口契约", "接口定义", "输入输出"),
            root_section("异常处理", "说明错误处理与降级策略", "异常处理", "降级策略"),
            root_section("验收标准", "定义模块验收标准", "验收标准", "验证方式"),
        ],
        required_root_sections=["模块名称与目标", "功能点清单", "接口定义"],
    ),
    WorkflowStage.FINAL_PRD: StageDefinition(
        stage=WorkflowStage.FINAL_PRD,
        execution_status=TaskStatus.GENERATING_PRD,
        artifact_filename="PRD.md",
        waiting_status=TaskStatus.WAITING_CONFIRM_FINAL_PRD,
        next_execution_status=None,
        tradeoff_done_status=TaskStatus.PRD_TRADEOFF_DONE,
        qc_done_status=TaskStatus.PRD_QC_DONE,
        generation_mode=GenerationMode.RECURSIVE_SECTION,
        overview_prompt_name="final_prd.overview.system.md",
        framework_root_prompt_name="final_prd.framework_root.system.md",
        framework_child_prompt_name="final_prd.framework_child.system.md",
        content_prompt_name="final_prd.content.system.md",
        suggested_root_sections=[
            root_section("项目概述", "总结产品定位与整体价值", "产品定位", "整体价值"),
            root_section("背景与目标", "说明背景、目标和成功标准", "业务背景", "产品目标"),
            root_section("用户画像与使用场景", "说明目标用户与关键场景", "目标用户", "使用场景"),
            root_section("功能范围与非范围", "明确功能边界", "功能范围", "非范围"),
            root_section("系统架构", "说明整体技术与系统架构", "系统架构", "关键边界"),
            root_section("核心流程", "说明关键业务流程", "核心流程", "主链路"),
            root_section("Roadmap", "总结分阶段计划", "阶段计划", "里程碑"),
            root_section("模块设计", "说明模块结构与职责", "模块结构", "模块职责"),
            root_section("模块功能说明", "展开模块能力与行为", "模块功能", "交互行为"),
            root_section("数据模型", "说明关键数据结构与字段", "数据模型", "关键字段"),
            root_section("状态管理", "说明状态与流转规则", "状态管理", "状态流转"),
            root_section("外部集成", "说明第三方与外部系统集成", "外部集成", "第三方依赖"),
            root_section("异常处理", "说明异常、降级与容错", "异常处理", "容错策略"),
            root_section("验收标准", "定义验收口径", "验收标准", "验收方式"),
            root_section("风险与待确认问题", "列出风险与待确认事项", "主要风险", "待确认问题"),
        ],
        required_root_sections=["背景与目标", "功能范围与非范围", "验收标准", "风险与待确认问题"],
    ),
}

EXECUTION_STATUS_TO_STAGE = {definition.execution_status: definition.stage for definition in STAGE_DEFINITIONS.values()}
WAITING_STATUS_TO_STAGE = {
    TaskStatus.WAITING_CONFIRM_SOLUTION: WorkflowStage.SOLUTION_DESIGN,
    TaskStatus.WAITING_CONFIRM_ROADMAP: WorkflowStage.ROADMAP_DESIGN,
    TaskStatus.WAITING_CONFIRM_MODULES: WorkflowStage.MODULE_SPLIT,
    TaskStatus.WAITING_CONFIRM_FUNCTIONS: WorkflowStage.MODULE_FUNCTION,
    TaskStatus.WAITING_CONFIRM_FINAL_PRD: WorkflowStage.FINAL_PRD,
}
