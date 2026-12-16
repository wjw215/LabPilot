from typing import Optional


_KNOWN_CATEGORIES = (
    "旅行装备",
    "户外运动",
    "数码配件",
    "家居生活",
    "美妆个护",
    "厨房餐饮",
    "办公学习",
    "母婴宠物",
)


_CATEGORY_ALIASES = {
    "旅行装备": ("行李箱", "旅行收纳", "颈枕", "眼罩", "旅行包"),
    "户外运动": ("露营灯", "登山杖", "露营凳", "户外"),
    "数码配件": ("耳机", "耳塞", "充电器", "扩展坞", "三脚架", "数码"),
    "家居生活": ("家居", "收纳盒", "收纳架", "茶具", "香器"),
    "美妆个护": ("美妆", "个护", "护肤", "化妆"),
    "厨房餐饮": ("厨房", "餐具", "餐盒", "厨具"),
    "办公学习": ("办公", "学习", "文具", "台灯"),
    "母婴宠物": ("母婴", "宠物", "婴儿"),
}


def _normalize_category(category: Optional[str], normalized_query: str) -> Optional[str]:
    """把模型给出的叶子类目收敛到目录一级类目；无法识别时不施加错误硬过滤。"""
    for known in _KNOWN_CATEGORIES:
        if category == known or (category and known in category):
            return known
    haystacks = [value for value in (category, normalized_query) if value]
    for known, aliases in _CATEGORY_ALIASES.items():
        if any(alias in value for value in haystacks for alias in aliases):
            return known
    return next((known for known in _KNOWN_CATEGORIES if known in normalized_query), None)
