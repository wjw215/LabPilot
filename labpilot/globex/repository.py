from typing import Awaitable, Callable, Optional
from .product import Product
from .product_repository import ProductRepository


class InMemoryProductRepository(ProductRepository):
    def __init__(self, products: list[Product]) -> None:
        seed = products
        self._products: dict[str, Product] = {p.product_id: p for p in seed}
        self._inventory_reader: Callable[[list[str]], Awaitable[dict[str, int]]] | None = None

    def bind_inventory(self, reader: Callable[[list[str]], Awaitable[dict[str, int]]]) -> None:
        self._inventory_reader = reader

    async def _refresh_inventory(self, products: list[Product]) -> list[Product]:
        if self._inventory_reader is not None:
            stocks = await self._inventory_reader([sku.sku_id for p in products for sku in p.skus])
            for product in products:
                for sku in product.skus:
                    sku.stock = stocks.get(sku.sku_id, 0)
        return products

    async def find_by_id(self, product_id: str) -> Optional[Product]:
        products = await self._refresh_inventory([self._products[product_id]] if product_id in self._products else [])
        return products[0] if products else None

    async def find_by_ids(self, product_ids: list[str]) -> list[Product]:
        return await self._refresh_inventory([self._products[pid] for pid in product_ids if pid in self._products])

    async def list_all(self) -> list[Product]:
        return await self._refresh_inventory(list(self._products.values()))
