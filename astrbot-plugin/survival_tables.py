"""外置的生存数据表：配方、工具等级、方块掉落与同产出提供者。

本文件只有数据。`survival_planner` 与 `task_graph` 读表生成计划与校验动作，
新增一种矿物、一把镐或一个替代提供者时只改这里，不改两者的分支。
名字一律使用去掉 ``minecraft:`` 的原版 id。

对应设计文档 ``docs/skill-library-design.md`` §7「如何做到不写死」：
配方表对齐 ``pre_item``、工具表对齐 ``pre_tool``、掉落表对齐 ``map_name``。
"""

# 起始八种原木（木板/原木按树种命名）。
STARTER_WOODS = ("oak", "birch", "spruce", "dark_oak", "acacia", "jungle", "mangrove", "cherry")

# Stock furnace recipe accepts any mix of these three stone items.
FURNACE_STONES = ("cobblestone", "cobbled_deepslate", "blackstone")

# 掉落表：产出物品 → 能产出它的方块名（观察到的方块名先去前缀再匹配）。
BLOCK_SOURCES = {
    "cobblestone": ("stone", "cobblestone"),
    "cobbled_deepslate": ("deepslate", "cobbled_deepslate"),
    "blackstone": ("blackstone",),
    "raw_iron": ("iron_ore", "deepslate_iron_ore"),
    "coal": ("coal_ore", "deepslate_coal_ore"),
    "raw_copper": ("copper_ore", "deepslate_copper_ore"),
    "lapis_lazuli": ("lapis_ore", "deepslate_lapis_ore"),
    "diamond": ("diamond_ore", "deepslate_diamond_ore"),
    "redstone": ("redstone_ore", "deepslate_redstone_ore"),
    "emerald": ("emerald_ore", "deepslate_emerald_ore"),
    "obsidian": ("obsidian",),
}

# 工具表：产出物品 → 采它所需的最低镐。
# 本路线在合成石镐之后才采煤，所以煤登记为石镐，与既有计划声明的前置事实一致；
# 原版允许木镐采煤，改成木镐会让 requires 失去唯一提供者而编译失败。
MINING_TOOL = {
    "cobblestone": "wooden_pickaxe",
    "cobbled_deepslate": "wooden_pickaxe",
    "blackstone": "wooden_pickaxe",
    "coal": "stone_pickaxe",
    "raw_iron": "stone_pickaxe",
    "raw_copper": "stone_pickaxe",
    "lapis_lazuli": "stone_pickaxe",
    "diamond": "iron_pickaxe",
    "redstone": "iron_pickaxe",
    "emerald": "iron_pickaxe",
    "obsidian": "diamond_pickaxe",
}

# 徒手可挖的方块名：没有掉落表行，因此不要求任何镐。
HAND_DIGGABLE = ("dirt", "grass_block", "sand", "gravel", "oak_log", "birch_log", "spruce_log",
                 "dark_oak_log", "acacia_log", "jungle_log", "mangrove_log", "cherry_log")

# 配方表：产出 → 材料(名, 数量)、单次产出、需要的站点、节点标题。
# ``planks`` 是占位名，具体树种由 ``survival_planner.wood()`` 按背包/观察结果补齐。
# ``alternatives`` 是「任选一组额外材料」：按顺序取第一组能凑齐的（火把的煤/木炭）。
RECIPES = {
    "stick": {"materials": [("planks", 2)], "output": 4, "station": "crafting_table", "title": "合成木棍"},
    "crafting_table": {"materials": [("planks", 4)], "output": 1, "station": None, "title": "合成便携工作台"},
    "furnace": {"materials": [("cobblestone", 8)], "output": 1, "station": "crafting_table", "title": "合成熔炉"},
    "wooden_pickaxe": {"materials": [("planks", 3), ("stick", 2)], "output": 1,
                       "station": "crafting_table", "title": "合成木镐"},
    "stone_pickaxe": {"materials": [("cobblestone", 3), ("stick", 2)], "output": 1,
                      "station": "crafting_table", "title": "合成石镐"},
    "iron_pickaxe": {"materials": [("iron_ingot", 3), ("stick", 2)], "output": 1,
                     "station": "crafting_table", "title": "合成铁镐"},
    "iron_sword": {"materials": [("iron_ingot", 2), ("stick", 1)], "output": 1,
                   "station": "crafting_table", "title": "合成铁剑"},
    "iron_axe": {"materials": [("iron_ingot", 3), ("stick", 2)], "output": 1,
                 "station": "crafting_table", "title": "合成铁斧"},
    "diamond_pickaxe": {"materials": [("diamond", 3), ("stick", 2)], "output": 1,
                        "station": "crafting_table", "title": "合成钻石镐"},
    # 火把：1 煤 + 1 木棍 → 4 支；没有煤时按 alternatives 改用 1 木炭。
    "torch": {"materials": [("stick", 1)], "alternatives": [[("coal", 1)], [("charcoal", 1)]],
              "output": 4, "station": None, "title": "合成火把"},
}
# 木板：1 原木 → 4 木板，徒手可合成，不需要站点。按树种各登记一行。
for _wood in STARTER_WOODS:
    RECIPES[f"{_wood}_planks"] = {"materials": [(f"{_wood}_log", 1)], "output": 4,
                                  "station": None, "title": "合成木板"}

# 熔炼表：产出 → 输入、可接受燃料、木板燃料换算。
# ``input`` 是规范输入（配方/页面用它做反查）；``inputs`` 给出可接受的同类输入
# （木炭可来自任意树种原木），计划器按 ``inputs`` 顺序取背包里有的那种。
SMELT = {
    "iron_ingot": {"input": "raw_iron", "solid_fuels": ("coal", "charcoal"),
                   "plank_fuel": True, "planks_per_item": 1},
    "charcoal": {"input": "oak_log", "inputs": tuple(f"{wood}_log" for wood in STARTER_WOODS),
                 "solid_fuels": ("coal",), "plank_fuel": True, "planks_per_item": 1},
    # 熟食：烤肉优先，生食不进目标链（生鸡肉等有饥饿风险）。
    "cooked_beef": {"input": "beef", "solid_fuels": ("coal", "charcoal"),
                    "plank_fuel": True, "planks_per_item": 1},
    "cooked_porkchop": {"input": "porkchop", "solid_fuels": ("coal", "charcoal"),
                        "plank_fuel": True, "planks_per_item": 1},
    "cooked_mutton": {"input": "mutton", "solid_fuels": ("coal", "charcoal"),
                      "plank_fuel": True, "planks_per_item": 1},
    "cooked_chicken": {"input": "chicken", "solid_fuels": ("coal", "charcoal"),
                       "plank_fuel": True, "planks_per_item": 1},
    "cooked_rabbit": {"input": "rabbit", "solid_fuels": ("coal", "charcoal"),
                      "plank_fuel": True, "planks_per_item": 1},
}

# 狩猎：目标熟食 → 生肉、可猎生物。``mob`` 必须在 ``task_graph.QUARRY`` 里。
HUNT = {
    "beef": ("cow",),
    "porkchop": ("pig",),
    "mutton": ("sheep",),
    "chicken": ("chicken",),
    "rabbit": ("rabbit",),
}

# 物品 id → 页面/日志里的中文名。缺省回落到 id 本身，所以加物品不必先加中文。
ITEM_LABELS = {
    "iron_pickaxe": "铁镐", "iron_sword": "铁剑", "iron_axe": "铁斧",
    "cooked_beef": "熟牛肉", "cooked_porkchop": "熟猪排", "cooked_mutton": "熟羊肉",
    "cooked_chicken": "熟鸡肉", "cooked_rabbit": "熟兔肉",
    "torch": "火把", "coal": "煤炭", "charcoal": "木炭", "stick": "木棍",
    "iron_ingot": "铁锭", "raw_iron": "粗铁", "cobblestone": "圆石",
    "crafting_table": "工作台", "furnace": "熔炉",
}


def label(item: str) -> str:
    """中文名，缺省回落到 id。"""
    return ITEM_LABELS.get(str(item).removeprefix("minecraft:"), str(item))


# 铁镐之后的里程碑（表驱动）。``items`` 是 (物品, 数量) 的验收证据；
# ``any`` 为真表示任一物品达标即完成（食物储备：任意一种熟食 6 个）；
# ``recipe_goal`` 为真表示这些物品必须先有配方/熔炼行，计划器按配方聚合材料。
MILESTONE_GOALS = {
    "iron_toolkit": {
        "title": "铁制工具包",
        "items": (("iron_pickaxe", 1), ("iron_sword", 1), ("iron_axe", 1)),
        "any": False,
        "seek": "iron_ore",
        "builder": "iron_tools",
    },
    "food_reserve": {
        "title": "食物储备",
        "items": (("cooked_beef", 6), ("cooked_porkchop", 6), ("cooked_mutton", 6),
                  ("cooked_chicken", 6), ("cooked_rabbit", 6)),
        "any": True,
        "seek": "coal_ore",
        "builder": "cooked_food",
    },
    "torches": {
        "title": "火把",
        "items": (("torch", 4),),
        "any": False,
        "seek": "coal_ore",
        "builder": "torches",
    },
}

# 镐的优先级（高 → 低）。选择时"已有同级或更好"就跳到下一档。
PICKAXES = ("diamond_pickaxe", "iron_pickaxe", "stone_pickaxe", "wooden_pickaxe")

# 每一档镐在背包里要凑齐的材料；木镐的木板由 ``wood()`` 现场补齐（可能先要合成），
# 因此登记为 None，表示"材料不预先查背包"。
PICKAXE_MATERIAL = {
    "diamond_pickaxe": ("diamond", 3),
    "iron_pickaxe": ("iron_ingot", 3),
    "stone_pickaxe": ("cobblestone", 3),
    "wooden_pickaxe": None,
}

# 同产出多提供者（有序策略）：键是产出，值是按顺序尝试的取得方式。
# `survival_planner` 按表顺序实现每条策略；策略失败后由调用方换下一个，
# 图层的等价机制是 `task_graph.compile_graph(unavailable=...)` 的有序 `from_any`。
PROVIDERS = {
    "planks": ("stock", "craft_from_log", "mine_visible_log"),
    "cobblestone": ("break_visible_stone", "probe_soil"),
    # 熔炼燃料的三种提供者：库存煤/炭 → 挖可见煤矿 → 拆一块木板。
    "fuel": ("stock_solid", "mine_visible_coal", "planks"),
}

# ``survey_terrain`` 的 seek 白名单（与 task_graph.action 的校验保持一致）。
SURVEY_SEEKS = ("wood", "stone", "iron_ore", "coal_ore")

# 产出物品 → 换区观察时使用的 seek 类别。
# ``seek`` 是客户端 ``MINERAL_SURVEYS`` 认识的类别；尚未进客户端白名单的矿
# 先回落到 ``stone``，因为换区时看的仍是「有没有可下挖的石面」。
SURVEY_SEEK = {
    "raw_iron": "iron_ore",
    "cobblestone": "stone",
    "coal": "coal_ore",
    "diamond": "stone",
}

# 洞口搜索失败分类：客户端回执里的结构化 `reason` 优先，旧客户端只有消息文本。
# 分类决定路线走向，所以按「地点真的没有洞口」→「洞口不安全」→「进不去」的顺序
# 匹配，避免旧消息 “附近没有安全可达且能进入的可见矿洞” 被 “不安全” 抢先命中。
CAVE_FAILURE_MARKERS = (
    ("no_mouth", ("附近没有安全可达", "附近没有安全可达且能进入的可见矿洞", "附近没有", "没有可达洞口",
                  "没有可见矿洞", "no_mouth")),
    ("mouth_unsafe", ("洞内落脚点已改变", "已有未退出的矿洞路线", "来路已改变",
                      "不安全", "unsafe", "moved", "route")),
    ("entry_failed", ("进不去", "无法进入", "未抵达", "进入失败", "entry_failed",
                      "navigation", "路径")),
)
CAVE_FAILURE_REASONS = ("no_mouth", "mouth_unsafe", "entry_failed", "unknown")
# 只有这两个分类说明「这片区域没有可用洞口」，可以累计成换下挖的证据。
CAVE_ABSENCE_REASONS = ("no_mouth",)

# ---------------------------------------------------------------------------
# 拾取失败分类。
#
# 「挖掘成功但拾取失败」以前只有一句 `服务端未确认拾取`，调度器无法区分
# 「掉落物还没生成（再等）」「被别的东西捡走了（没得等）」「掉进岩浆（绝不能去）」。
# 客户端现在在消息里带 `[pickup:<reason>]`，这里给出每种原因该怎么处理：
# ``retry`` = 同一节点可以重试（掉落物可能仍在，或还在下落）；
# ``relocate`` = 换目标，这个掉落物已经没有价值；
# ``report`` = 直接报告，不再重试。
PICKUP_MARKERS = (
    ("no_entity", ("掉落物实体仍未生成", "no_entity")),
    ("stolen", ("已被其他实体拾取", "stolen")),
    ("danger", ("掉进危险处", "danger")),
    ("unreachable", ("走不过去", "unreachable")),
)
PICKUP_REASONS = ("no_entity", "stolen", "danger", "unreachable", "unknown")
PICKUP_ACTION = {
    "no_entity": "retry",
    "stolen": "relocate",
    "danger": "relocate",
    "unreachable": "relocate",
    "unknown": "report",
}

# ---------------------------------------------------------------------------
# 分派表（Odyssey 的 ``match`` / ``act`` 五张递归分派表的最小等价物）
#
# 目标产出 → 取得它的技能序列。调度器只查表，不写 ``if item == "diamond"``。
# 每一步是 ``(技能, 参数模板)``；``{item}``/``{block}``/``{tool}`` 等占位符在
# 实例化时由观察结果与背包补全。新增一种物品 = 加一行 ``GOAL_CHAINS``。
# ---------------------------------------------------------------------------

# 技能 id → 原子 op。地形类技能 id 与 op 同名；物品类用短 id，
# 便于模型引用，且仍然只能落到 ``task_graph.ACTIONS`` 白名单里。
# ``explore`` 是内部兜底技能，不登记，模型不能选。
SKILL_OP = {
    "survey": "survey_terrain",
    "mine": "dig_block",
    "collect": "collect_items",
    "craft": "craft",
    "place": "place_block",
    "smelt": "furnace_process",
    "goto": "goto",
    "hunt": "hunt",
    "barter": "barter",
    "follow_eye": "follow_eye",
    "dragon_fight": "dragon_fight",
    "build_portal": "build_portal",
    "ignite_portal": "ignite_portal",
    "enter_portal": "enter_portal",
    "insert_eye": "insert_eye",
    "fill_bucket": "fill_bucket",
    "pour_water": "pour_water",
    "cave_enter": "cave_enter",
    "cave_inspect": "cave_inspect",
    "cave_exit": "cave_exit",
    "mine_descent": "mine_descent",
    "soil_staircase": "soil_staircase",
    "stair_exit": "stair_exit",
    # eat / equip_best were in ACTIONS + PARAM_SCHEMA but missing here, so
    # skill_catalog() never offered them; run_code is the code-mode tier.
    "eat": "eat",
    "equip_best": "equip_best",
    "run_code": "run_code",
}

# 每个 op 的参数 schema：必需参数、可选参数及其取值域。
# ``task_graph.action`` 是权威校验，这张表让调度器与提示词能提前筛出非法参数，
# 并保证「模型只能填表里有的参数」。
PARAM_SCHEMA = {
    "goto": {"required": ("target",), "optional": (), "enums": {}},
    "dig_block": {"required": ("target",), "optional": ("probe",), "enums": {"probe": (True,)}},
    "place_block": {"required": ("target", "item"), "optional": (), "enums": {}},
    "furnace_process": {"required": ("target", "item", "count"), "optional": ("fuel",), "enums": {}},
    "build_portal": {"required": ("target",), "optional": (), "enums": {}},
    "ignite_portal": {"required": ("target",), "optional": (), "enums": {}},
    "enter_portal": {"required": ("target",), "optional": (), "enums": {}},
    "insert_eye": {"required": ("target",), "optional": (), "enums": {}},
    "fill_bucket": {"required": ("target",), "optional": (), "enums": {}},
    "pour_water": {"required": ("target",), "optional": (), "enums": {}},
    "craft": {"required": ("item", "count"), "optional": (), "enums": {}},
    "collect_items": {"required": ("item", "count"), "optional": (), "enums": {}},
    "eat": {"required": (), "optional": (), "enums": {}},
    "equip_best": {"required": (), "optional": (), "enums": {}},
    "hunt": {"required": ("mob",), "optional": (), "enums": {}},
    "barter": {"required": (), "optional": (), "enums": {}},
    "follow_eye": {"required": (), "optional": (), "enums": {}},
    "dragon_fight": {"required": (), "optional": (), "enums": {}},
    "explore": {"required": ("seek",), "optional": (), "enums": {"seek": SURVEY_SEEKS}},
    "survey_terrain": {"required": ("seek",), "optional": (), "enums": {"seek": SURVEY_SEEKS}},
    "soil_staircase": {"required": (), "optional": (), "enums": {}},
    "stair_exit": {"required": (), "optional": (), "enums": {}},
    "cave_enter": {"required": (), "optional": (), "enums": {}},
    "cave_inspect": {"required": (), "optional": (), "enums": {}},
    "cave_exit": {"required": (), "optional": (), "enums": {}},
    "mine_descent": {"required": (), "optional": (), "enums": {}},
    # run_code: code-mode tier. ``language``/``expected`` domains are enforced
    # by task_graph.action (the authority); listed here so catalogs/prompts
    # can show the shape. ``expected`` items are evidence predicates.
    "run_code": {"required": ("language", "code", "timeout_seconds", "expected"), "optional": (),
                 "enums": {"language": ("javascript", "python")}},
}

# 目标物品 → 有序技能步骤。每步是 ``(技能 id, 参数)``，参数里可用占位符：
# ``{output}`` 目标产出、``{sources}`` 掉落表键、``{tool}`` 登记的最低镐。
# ``mine`` 展开为「挖方块 + 拾取」两个节点（同 ``dig_nodes``），``smelt`` 展开为一个
# 熔炼节点，``hunt`` 展开为「狩猎 + 拾取」两个节点，``craft`` 按配方表展开。
# 加一种物品 = 加一行；``ore_plan``/``diamond_plan`` 与调度器都不需改。
#
# 依赖不是写死的边列表，而是每一步自己声明它需要的上游事实：
# * ``needs``：该步输入物（如 iron_sword 需要 iron_ingot），由 ``compile_graph``
#   按「谁产出这个事实」自动连边，因此铁剑必须先熔出铁锭；
# * ``tool``：采矿步骤声明登记的最低镐（粗铁需要石镐）；
# * ``station``：需要工作台/熔炉的步骤声明站点事实。
# ``goal_requires`` 用于「这个目标本身还差什么」的报表，与 ``needs`` 同源。
GOAL_CHAINS = {
    "cobblestone": ({"skill": "mine", "sources": "cobblestone"},),
    "raw_iron": ({"skill": "mine", "sources": "raw_iron"},),
    "coal": ({"skill": "mine", "sources": "coal"},),
    "diamond": ({"skill": "mine", "sources": "diamond"},),
    "iron_ingot": ({"skill": "mine", "sources": "raw_iron"},
                   {"skill": "smelt", "input": "raw_iron", "fuel": ("coal", "charcoal")}),
    # 铁剑：2 铁锭 + 1 木棍，需要工作台。铁锭由铁锭链上游产出。
    "iron_sword": ({"skill": "smelt", "input": "raw_iron", "fuel": ("coal", "charcoal"),
                    "count": 2, "needs": ("raw_iron",), "station": "crafting_table",
                    "produce": "iron_ingot"},
                   {"skill": "craft", "item": "iron_sword", "count": 1,
                    "needs": ("iron_ingot", "stick"), "station": "crafting_table"}),
    # 铁斧：3 铁锭 + 2 木棍，需要工作台。
    "iron_axe": ({"skill": "smelt", "input": "raw_iron", "fuel": ("coal", "charcoal"),
                  "count": 3, "needs": ("raw_iron",), "station": "crafting_table",
                  "produce": "iron_ingot"},
                 {"skill": "craft", "item": "iron_axe", "count": 1,
                  "needs": ("iron_ingot", "stick"), "station": "crafting_table"}),
    # 铁镐：3 铁锭 + 2 木棍（已有 iron_plan 的专用路线，这里登记同一张表）。
    "iron_pickaxe": ({"skill": "smelt", "input": "raw_iron", "fuel": ("coal", "charcoal"),
                      "count": 3, "needs": ("raw_iron",), "station": "crafting_table",
                      "produce": "iron_ingot"},
                     {"skill": "craft", "item": "iron_pickaxe", "count": 1,
                      "needs": ("iron_ingot", "stick"), "station": "crafting_table"}),
    # 木板：1 原木 → 4 木板，徒手合成。
    "oak_planks": ({"skill": "craft", "item": "oak_planks", "count": 1, "needs": ("oak_log",)},),
    # 木棍：2 木板 → 4 木棍，需要工作台。
    "stick": ({"skill": "craft", "item": "stick", "count": 1,
               "needs": ("oak_planks",), "station": "crafting_table"},),
    # 木炭：熔炼任意原木。缺煤时火把链用它。一行也必须是元组：分派器按
    # `GOAL_CHAINS[output][0]` 读取链头，裸字典会以 KeyError: 0 崩溃。
    "charcoal": ({"skill": "smelt", "input": "oak_log", "fuel": ("coal",),
                  "count": 1, "needs": ("oak_log",)},),
    # 火把：1 煤或 1 木炭 + 1 木棍 → 4 支。``alternatives`` 声明「煤或木炭」。
    "torch": ({"skill": "craft", "item": "torch", "count": 1,
               "needs": ("stick",), "alternatives": ("coal", "charcoal")},),
    # 熟食：hunt → collect → smelt。烤肉优先，生食不进目标链。
    "cooked_beef": ({"skill": "hunt", "mob": "cow", "drops": "beef", "count": 6},
                    {"skill": "smelt", "input": "beef", "fuel": ("coal", "charcoal"),
                     "count": 6, "station": "furnace"}),
    "cooked_porkchop": ({"skill": "hunt", "mob": "pig", "drops": "porkchop", "count": 6},
                        {"skill": "smelt", "input": "porkchop", "fuel": ("coal", "charcoal"),
                         "count": 6, "station": "furnace"}),
    "cooked_mutton": ({"skill": "hunt", "mob": "sheep", "drops": "mutton", "count": 6},
                      {"skill": "smelt", "input": "mutton", "fuel": ("coal", "charcoal"),
                       "count": 6, "station": "furnace"}),
    "cooked_chicken": ({"skill": "hunt", "mob": "chicken", "drops": "chicken", "count": 6},
                       {"skill": "smelt", "input": "chicken", "fuel": ("coal", "charcoal"),
                        "count": 6, "station": "furnace"}),
    "cooked_rabbit": ({"skill": "hunt", "mob": "rabbit", "drops": "rabbit", "count": 6},
                      {"skill": "smelt", "input": "rabbit", "fuel": ("coal", "charcoal"),
                       "count": 6, "station": "furnace"}),
}


def blocks_for(output: str) -> tuple[str, ...]:
    """返回能产出 ``output`` 的方块名；表里没有就抛 KeyError，避免静默兜底。"""
    return BLOCK_SOURCES[output]


def mining_tool(output: str) -> str:
    """采 ``output`` 需要的最低镐；未登记的物品按木镐处理（只用于非矿物掉落）。"""
    return MINING_TOOL.get(output, "wooden_pickaxe")


def output_for_block(name: str) -> str | None:
    """Reverse drop-table lookup: block name → the item it drops.

    This lets a model-chosen ``mine`` bind to a newly registered ore without a
    planner branch: add a ``BLOCK_SOURCES`` row and the reverse lookup follows.
    """
    for output, blocks in BLOCK_SOURCES.items():
        if name in blocks:
            return output
    return None


def recipe(item: str) -> dict:
    """返回 ``item`` 的配方表项。"""
    return RECIPES[item]


def providers_for(output: str) -> tuple[str, ...]:
    """返回 ``output`` 的有序提供者策略；表里没有登记就返回空元组。"""
    return PROVIDERS.get(output, ())


def milestone_goal(name: str) -> dict:
    """返回一个里程碑目标的表项（含 items/any/seek）。"""
    return MILESTONE_GOALS[name]


def milestone_items(name: str) -> tuple[tuple[str, int], ...]:
    """里程碑的验收证据：``(物品, 数量)`` 列表。"""
    return MILESTONE_GOALS[name]["items"]


def milestone_complete(name: str, inventory: dict) -> bool:
    """按表判断里程碑是否已满足。``inventory`` 的键带 ``minecraft:`` 前缀。

    ``any`` 里程碑（食物储备）任一物品达标即完成；其余必须全部达标。
    """
    goal = MILESTONE_GOALS[name]
    checks = [inventory.get(f"minecraft:{item}", 0) >= count for item, count in goal["items"]]
    return any(checks) if goal["any"] else all(checks)


def milestone_remaining(inventory: dict) -> list[str]:
    """还差哪些里程碑（按 ``MILESTONE_GOALS`` 表顺序），给页面显示「下一步」。

    未完成的里程碑展开成 ``名字: 物品 已有/需要``，让页面不必自己再算一遍。
    """
    if not isinstance(inventory, dict):
        inventory = {}
    remaining = []
    for name, goal in MILESTONE_GOALS.items():
        if milestone_complete(name, inventory):
            continue
        wanted = ", ".join(f"{ITEM_LABELS.get(item, item)} {inventory.get(f'minecraft:{item}', 0)}/{count}"
                           for item, count in goal["items"])
        remaining.append(f"{goal['title']}（{wanted}）")
    return remaining


def milestone_gap(name: str, inventory: dict) -> str:
    """一个里程碑还缺什么的一句话说明；已完成返回空串。"""
    goal = MILESTONE_GOALS[name]
    missing = [(item, count, inventory.get(f"minecraft:{item}", 0))
               for item, count in goal["items"]
               if inventory.get(f"minecraft:{item}", 0) < count]
    if not missing:
        return ""
    if goal["any"]:
        best = max(missing, key=lambda row: row[2])
        return (f"{goal['title']}材料不足：任一熟食需要 {best[1]} 个，"
                f"当前最多 {best[0]} {best[2]} 个")
    return f"{goal['title']}材料不足：" + "、".join(
        f"{item} {have}/{need}" for item, need, have in missing)


def chain_remaining(inventory: dict) -> list[dict]:
    """里程碑相关产出链里还没满足的中间目标，按表顺序，附上缺的上游物品。

    只覆盖 ``MILESTONE_GOALS`` 用到的物品（铁制工具、熟食、火把），不列出
    圆石、钻石这类更早或更远的链：页面问的是「铁镐之后做什么」，答案不该被
    已经完成的开局材料淹没。
    """
    if not isinstance(inventory, dict):
        inventory = {}
    wanted = {item for goal in MILESTONE_GOALS.values() for item, _ in goal["items"]}
    remaining = []
    for output, chain in GOAL_CHAINS.items():
        if output not in wanted or inventory.get(f"minecraft:{output}", 0):
            continue
        missing = []
        for step in chain:
            source = step.get("sources") or step.get("input") or step.get("drops")
            if not source:
                continue
            source = str(source).removeprefix("minecraft:")
            if not inventory.get(f"minecraft:{source}", 0) and source not in missing:
                missing.append(source)
        remaining.append({"item": output, "missing": missing})
    return remaining


def recipe_materials(item: str) -> list[tuple[str, int]]:
    """配方材料；``alternatives`` 取第一个能由调用方满足的分支（这里只返回首选）。"""
    row = RECIPES[item]
    return list(row["materials"])


def chain_needs(output: str) -> tuple[str, ...]:
    """目标链的外部输入：``needs`` 与 ``alternatives`` 的并集，按出现顺序去重。

    用于「材料不足时指出缺什么」：这些是链自己不能产出的上游事实。
    """
    produced = {step.get("produce") or step.get("item") or step.get("drops")
                for step in GOAL_CHAINS.get(output, ())}
    needed = []
    for step in GOAL_CHAINS.get(output, ()):
        for name in (*step.get("needs", ()), *step.get("alternatives", ())):
            if name not in produced and name not in needed:
                needed.append(name)
    return tuple(needed)
