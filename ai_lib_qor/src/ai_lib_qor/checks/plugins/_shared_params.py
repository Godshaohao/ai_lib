"""Shared parameter schemas and canonical tone mappings for Layer-3 check plugins."""

BREAKING_POLICY_PARAM = {
    'key': 'breaking_change_policy',
    'label': '破坏性接口变更处置策略',
    'type': 'select',
    'default': 'info',
    'options': [
        {'value': 'info', 'label': '仅记录差异 (info)：汇总保持 PASS，差异写入明细'},
        {'value': 'warn', 'label': '告警待复核 (warn)：存在删除/方向/尺寸/电压变化时判无法判定'},
        {'value': 'fail', 'label': '严格拦截 (fail)：存在破坏性接口变更直接判失败'},
    ],
    'help': '控制删 Macro/Cell/Pin、Pin 方向变化、尺寸变化或工作条件电压变化时的规则结论级别。',
}

TONE_TO_CSS_CLASS: dict[str, str] = {
    'ok': 'tag-new',
    'info': 'tag-updated',
    'warn': 'tag-partial',
    'fail': 'tag-failed',
    'muted': 'tag-inherited',
}
