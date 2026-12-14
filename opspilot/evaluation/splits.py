"""实验配置边界：积累集/验证集/最终测试集互斥。"""

from pydantic import BaseModel, Field, model_validator


class DatasetSplits(BaseModel):
    accumulation: list[str] = Field(default_factory=list)
    validation: list[str] = Field(default_factory=list)
    test: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def disjoint(self):
        groups = [self.accumulation, self.validation, self.test]
        for group in groups:
            if len(group) != len(set(group)):
                raise ValueError("Duplicate cases")
        if any(set(groups[i]) & set(groups[j]) for i, j in [(0, 1), (0, 2), (1, 2)]):
            raise ValueError("Dataset splits overlap")
        return self

    def require(self, case_id, split):
        if split not in {"accumulation", "validation", "test"} or case_id not in getattr(
            self, split
        ):
            raise ValueError("Case not assigned to requested split")
