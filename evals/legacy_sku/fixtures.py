"""原实验的输入约定和旧工具定义，与应用的 Globex 工具隔离。"""
from decimal import Decimal
import json
from typing import Annotated
from pydantic import Field, field_validator
from labpilot.local.tools import Query
from ..suites import CATALOG, inputs

DESCRIPTION = "查本地人民币商品样本。query保留商品原意、用途和偏好。明确品名时提取核心品类product_type；明确要求的属性、型号和数值单位拆到required_specs，预算上限填max_yuan。开放需求不推测限制，查无结果时不得放宽硬约束。"


class Products(Query):
    max_yuan: int | float | None = Field(default=None, gt=0, le=10000000,allow_inf_nan=False)
    product_type: str | None = Field(default=None,min_length=1,max_length=40,
        description="用户明确要的品类名，只填中心名词，不含品牌和修饰词。开放式用途询问时留空，不猜品类")
    required_specs: list[Annotated[str,Field(min_length=1,max_length=50)]] = Field(default_factory=list,max_length=8,
        description="仅用户明确必备的规格，逐项核验同一型号和 SKU，保留数字和单位，使用简短词组。偏好只放 query")

    @field_validator("product_type",mode="before")
    @classmethod
    def optional_category(cls,value):
        return None if isinstance(value,str) and not value.strip() else value

    @field_validator("product_type","required_specs")
    @classmethod
    def non_empty(cls,value):
        if value is not None and any(not v.strip() for v in ([value] if isinstance(value,str) else value)):
            raise ValueError("品类和规格不能是空白")
        return value

    def search_args(self):
        return self.query,self.max_yuan,self.product_type,self.required_specs


def product_cases():
    products, offers = {}, {}
    with CATALOG.open(encoding="utf8") as f:
        for line in f:
            item=json.loads(line)
            key=item["canonical_product_id"]
            products[item["product_id"]]=key
            for sku in item["skus"]:
                if sku["currency"]=="CNY" and sku["stock"]>0:
                    offers[sku["sku_id"]]=(key,int(Decimal(str(sku["price_major"]))*100))
    for i,row in enumerate(inputs("globex"),1):
        case=dict(id=f"gx-{i:02}",group="globex-"+row["kind"],query=row["query"],
                  budget=row.get("price_max_major"))
        if row.get("ship_to") or row.get("excluded_material_tags"):
            case["skip"]="未提供海外配送或材质排除接口"
        mapped=list(dict.fromkeys(products[p] for p in row["relevant"]))
        eligible={key for key,cents in offers.values() if case["budget"] is None or cents<=100*case["budget"]}
        gold=[key for key in mapped if key in eligible]
        if not gold:
            case.setdefault("skip","无可购人民币标注")
        yield dict(case,gold=gold),offers
    for row in inputs("lab"):
        yield dict(id=row["id"],group="lab-budget",query=row["query"],
                   budget=row["price_max_major"],gold=row["relevant"]),offers


