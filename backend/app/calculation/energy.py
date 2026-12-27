"""普通自动回能上限为 10。已有超额能量不因回能被扣回上限。"""


def recover_energy(before: int, value: int | float, limit: int | None = None) -> int:
    ceiling = 10 if limit is None else limit
    return max(before, min(int(before + value), ceiling))
