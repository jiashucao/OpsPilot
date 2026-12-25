"""公开类型名称归一化；只匹配完整标识，不从当前案例答案推导候选。"""

import re

ALIASES = (
    (r"service_env_var_(?:addr|address)_mismatch", "service_env_var_address_mismatch"),
    (r"pvc_storage_?class_mismatch", "pvc_storage_class_mismatch"),
    (r"(?:insufficient_cpu|cpu_capacity_mismatch)", "cpu_capacity_mismatch"),
    (r"(?:insufficient_memory|memory_capacity_mismatch)", "memory_capacity_mismatch"),
    (r"(?:cordoned_nodes|node_cordon_mismatch)", "node_cordon_mismatch"),
)

NORMALIZATION_VERSION = "diagnosis-format-v1"

MECHANISM_GUIDANCE = """按具体机制选择类型，不能只按症状命名：
code_busy_loop：已观察到无sleep/yield/阻塞I/O的忙等循环；平均CPU不高不能单独否定该语句机制。
code_artificial_delay：有明确等待/阻塞延迟证据；只有响应慢不足以确认此类型。
code_missing_parameter：实际调用/请求遗漏必需参数；不能仅凭报错含missing就判定。
code_wrong_return：代码产生错误返回值或响应，需引用相应语句和行为证据。
pod/node网络延迟与丢包：TCP建连成功不排除延迟或间歇丢包；重传升高也不能单独区分二者。
区分代码存在、路径已触发和性能因果；观测窗口不符或机制无法区分时保留不确定性，必要时选unknown。
component遵守公开Requires Target类别；实际涉及的其他节点/资源保留在summary/evidence，不能替代目标类别。
"""


def normalize_component(value, candidates=()):
    """仅消除书写差异；裸名称必须在公开目录中唯一，不依据答案推断归属。"""
    if not isinstance(value, str):
        return value
    value = value.strip().strip("`\"'").strip().lower()
    # 不消除名称内部的连字符，也不截取Pod后缀、句子或多个候选。
    match = re.fullmatch(r"(app|node|namespace)\s*[/：:]\s*([a-z0-9][a-z0-9.-]*)", value)
    if match:
        return "/".join(match.groups())
    if re.fullmatch(r"[a-z0-9][a-z0-9.-]*", value):
        matches = [item for item in candidates if item.rsplit("/", 1)[-1] == value]
        if len(matches) == 1:
            return matches[0]
    return value


def public_components(root, load_module, system):
    """来自官方全局契约，与当前案例metadata及故障类型无关。"""
    contracts = root / "agents/cloudops_agent/runtime/contracts.py"
    if not contracts.is_file():
        return ()
    module = load_module(root, "agents.cloudops_agent.runtime.contracts")
    system = "train-ticket" if system == "trainticket" else system
    return tuple(
        sorted(
            {"app/" + name for name in module.SYSTEM_VALID_SERVICES.get(system, ())}
            | {"node/" + name for name in module.VALID_NODES}
            | {"namespace/" + name for name in module.SYSTEM_VALID_NAMESPACES.get(system, ())}
        )
    )


def normalize_fault_type(value: str) -> str:
    value = value.strip().strip("`\"'")
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    value = re.sub(r"[\s-]+", "_", value.lower())
    for pattern, canonical in ALIASES:
        if re.fullmatch(pattern, value):
            return canonical
    return value


def public_fault_types(root, load_module):
    # contracts是官方全局输出规范；不访问benchmark、metadata或过程标注。
    contracts = root / "agents/cloudops_agent/runtime/contracts.py"
    values = {path.stem for path in (root / "fault_knowledge").glob("*.yaml")}
    if contracts.is_file():
        module = load_module(root, "agents.cloudops_agent.runtime.contracts")
        values.update(
            re.findall(
                r"^\s*-\s+([a-z][a-z0-9_]*)\s+\(Requires Target:",
                module.root_cause_list_str,
                flags=re.MULTILINE,
            )
        )
    return tuple(sorted({normalize_fault_type(value) for value in values} | {"unknown"}))


def public_fault_contracts(root, load_module):
    """只解析全局输出契约中的目标类别与定义，不推导当前故障答案。"""
    if not (root / "agents/cloudops_agent/runtime/contracts.py").is_file():
        return {}
    module = load_module(root, "agents.cloudops_agent.runtime.contracts")
    return {
        normalize_fault_type(name): {"target": target.lower(), "description": description.strip()}
        for name, target, description in re.findall(
            r"^\s*-\s+([a-z][a-z0-9_]*)\s+\(Requires Target:\s*(APP|NODE|NAMESPACE)\):\s*([^\n]+)",
            module.root_cause_list_str,
            flags=re.MULTILINE,
        )
    }
