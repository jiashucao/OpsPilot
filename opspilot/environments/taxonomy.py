"""公开类型名称归一化；只匹配完整标识，不从当前案例答案推导候选。"""

import re

ALIASES = (
    (r"service_env_var_(?:addr|address)_mismatch", "service_env_var_address_mismatch"),
    (r"pvc_storage_?class_mismatch", "pvc_storage_class_mismatch"),
    (r"(?:insufficient_cpu|cpu_capacity_mismatch)", "cpu_capacity_mismatch"),
    (r"(?:insufficient_memory|memory_capacity_mismatch)", "memory_capacity_mismatch"),
    (r"(?:cordoned_nodes|node_cordon_mismatch)", "node_cordon_mismatch"),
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
