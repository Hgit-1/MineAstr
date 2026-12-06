package com.mineastr.record;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * The field catalogue: the single source of truth for what a record contains,
 * where it comes from, which tier emits it, and roughly how many bytes it costs.
 *
 * <p>{@code docs/record-mod.md} is generated from the same table, and
 * {@code tools/record_stats.py} reads the exported {@code record-schema.json} so
 * a field that exists in Java but is missing from the docs is detectable rather
 * than assumed. The class has no Minecraft dependency on purpose.</p>
 */
public final class RecordField {

    /** Where the value is produced. */
    public enum Source {
        SERVER_TICK("server tick (player entity)"),
        SERVER_EVENT("NeoForge server event"),
        SERVER_SCAN("periodic server scan"),
        CLIENT_EVENT("NeoForge client event"),
        CLIENT_TICK("client tick"),
        AGENT("Agent via /mineastr agent-internal or WebSocket"),
        RECORDER("recorder itself");

        private final String label;

        Source(String label) {
            this.label = label;
        }

        public String label() {
            return label;
        }
    }

    /** Coarse value type used for the schema export and the Python reader. */
    public enum Kind {
        NUMBER("number"),
        INTEGER("integer"),
        BOOLEAN("boolean"),
        STRING("string"),
        VECTOR3("vec3"),
        OBJECT("object"),
        ARRAY("array"),
        NULLABLE("nullable");

        private final String wireName;

        Kind(String wireName) {
            this.wireName = wireName;
        }

        public String wireName() {
            return wireName;
        }
    }

    public final String group;
    public final String name;
    public final String path;
    public final Kind kind;
    public final Source source;
    public final RecordLevel level;
    public final int bytes;
    public final String note;

    private RecordField(String group, String name, String path, Kind kind, Source source,
            RecordLevel level, int bytes, String note) {
        this.group = group;
        this.name = name;
        this.path = path;
        this.kind = kind;
        this.source = source;
        this.level = level;
        this.bytes = bytes;
        this.note = note;
    }

    public String qualifiedName() {
        return group + "." + name;
    }

    private static final List<RecordField> FIELDS = new ArrayList<>();

    private static void add(String group, String name, Kind kind, Source source, RecordLevel level,
            int bytes, String note) {
        FIELDS.add(new RecordField(group, name, group + "." + name, kind, source, level, bytes, note));
    }

    static {
        // ---- player state (snapshot, every state_interval_ticks) --------------
        String g = "player";
        add(g, "name", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 18, "玩家名");
        add(g, "uuid", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 38, "稳定身份，用于跨会话对齐");
        add(g, "role", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 16, "human / agent，决定输入来源标签");
        add(g, "dimension", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 30, "minecraft:overworld 等");
        add(g, "pos", Kind.VECTOR3, Source.SERVER_TICK, RecordLevel.MINIMAL, 34, "精确坐标，4 位小数");
        add(g, "velocity", Kind.VECTOR3, Source.SERVER_TICK, RecordLevel.MINIMAL, 34, "tick 位移速度向量");
        add(g, "yaw", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 10, "水平朝向角度");
        add(g, "pitch", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 10, "垂直朝向角度");
        add(g, "y_head_rot", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "头部独立朝向");
        add(g, "on_ground", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "是否着地");
        add(g, "sneaking", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "潜行状态");
        add(g, "sprinting", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "疾跑状态");
        add(g, "swimming", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "游泳/爬行");
        add(g, "fall_flying", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "鞘翅飞行");
        add(g, "flying", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "创造/旁观飞行");
        add(g, "in_water", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "身体在水中");
        add(g, "in_lava", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "身体在岩浆中");
        add(g, "eye_height", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "当前姿态眼睛高度");
        add(g, "health", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "当前血量");
        add(g, "max_health", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "最大血量（含属性修饰）");
        add(g, "absorption", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 9, "伤害吸收金心");
        add(g, "armor", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "护甲值");
        add(g, "food", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "饥饿点 0-20");
        add(g, "saturation", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "饱和度");
        add(g, "exhaustion", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "消耗度");
        add(g, "xp_level", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "经验等级");
        add(g, "xp_progress", Kind.NUMBER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "当前级进度");
        add(g, "xp_total", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 9, "累计经验点");
        add(g, "air", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "剩余呼吸 tick");
        add(g, "max_air", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "最大呼吸 tick");
        add(g, "fire_ticks", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "剩余燃烧 tick");
        add(g, "game_mode", Kind.STRING, Source.SERVER_TICK, RecordLevel.STANDARD, 14, "survival/creative/...");
        add(g, "biome", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 34, "生物群系 id");
        add(g, "light_sky", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "天空光 0-15");
        add(g, "light_block", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "方块光 0-15");
        add(g, "light_raw", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "综合亮度");
        add(g, "can_see_sky", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "头顶是否露天");
        add(g, "feet_block", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 36, "脚下方块 id");
        add(g, "stand_block", Kind.STRING, Source.SERVER_TICK, RecordLevel.MINIMAL, 36, "所在方块 id");
        add(g, "eye_block", Kind.STRING, Source.SERVER_TICK, RecordLevel.STANDARD, 36, "眼睛所在方块（水下/岩浆判定）");
        add(g, "block_pos", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.MINIMAL, 28, "取整后的方块坐标");
        add(g, "is_sleeping", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "是否在床中");
        add(g, "is_vehicle", Kind.STRING, Source.SERVER_TICK, RecordLevel.STANDARD, 26, "乘坐的实体类型");
        add(g, "tick", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 10, "服务端 tick 计数");
        add(g, "game_time", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 12, "世界总游戏刻");
        add(g, "day_time", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 10, "昼夜时间");
        add(g, "raining", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "是否下雨");
        add(g, "thundering", Kind.BOOLEAN, Source.SERVER_TICK, RecordLevel.STANDARD, 10, "是否雷暴");

        // ---- status effects ---------------------------------------------------
        g = "effects";
        add(g, "count", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.MINIMAL, 8, "生效状态数量");
        add(g, "entries", Kind.ARRAY, Source.SERVER_TICK, RecordLevel.MINIMAL, 210, "每项含 id/amplifier/duration/ambient/visible");

        // ---- held items / armor ----------------------------------------------
        g = "held";
        add(g, "main_hand", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "主手物品");
        add(g, "off_hand", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "副手物品");
        add(g, "helmet", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "头盔");
        add(g, "chestplate", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "胸甲");
        add(g, "leggings", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "护腿");
        add(g, "boots", Kind.OBJECT, Source.SERVER_TICK, RecordLevel.STANDARD, 150, "靴子");
        add(g, "selected_slot", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "快捷栏选中槽 0-8");

        // ItemStack sub-fields, shared by held/inventory/container entries.
        g = "item";
        add(g, "id", Kind.STRING, Source.SERVER_TICK, RecordLevel.STANDARD, 30, "注册名 minecraft:iron_pickaxe");
        add(g, "count", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "堆叠数量");
        add(g, "damage", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 9, "已用耐久值");
        add(g, "max_damage", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 9, "最大耐久");
        add(g, "enchantments", Kind.ARRAY, Source.SERVER_TICK, RecordLevel.STANDARD, 46, "附魔 id:等级列表");
        add(g, "custom_name", Kind.STRING, Source.SERVER_TICK, RecordLevel.STANDARD, 34, "玩家自定义名（无则省略）");
        add(g, "slot", Kind.INTEGER, Source.SERVER_TICK, RecordLevel.STANDARD, 8, "槽位索引");

        // ---- inventory --------------------------------------------------------
        g = "inventory";
        add(g, "slots", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 1800, "36 主背包 + 9 快捷栏逐格");
        add(g, "armor", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 420, "四件护甲");
        add(g, "off_hand", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 130, "副手槽");
        add(g, "selected", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "选中快捷栏槽");
        add(g, "empty_slots", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "空格数量");
        add(g, "hash", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 18, "内容指纹，用于去重");
        add(g, "delta.kind", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 16, "add/remove/replace/swap/count");
        add(g, "delta.slot", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "变化的槽位");
        add(g, "delta.before", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.STANDARD, 60, "变化前物品摘要");
        add(g, "delta.after", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.STANDARD, 60, "变化后物品摘要");
        add(g, "delta.cause", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 22, "pickup/drop/craft/use/container/unknown");

        // ---- container --------------------------------------------------------
        g = "container";
        add(g, "menu_type", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 32, "菜单类型 id");
        add(g, "container_id", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "网络容器 id");
        add(g, "size", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "槽位总数");
        add(g, "block_pos", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.STANDARD, 28, "若为方块容器");
        add(g, "items", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 1400, "容器内容");

        // ---- raw input --------------------------------------------------------
        g = "input";
        add(g, "device", Kind.STRING, Source.CLIENT_EVENT, RecordLevel.FULL, 12, "keyboard/mouse");
        add(g, "key", Kind.STRING, Source.CLIENT_EVENT, RecordLevel.FULL, 22, "GLFW 键名或按键绑定名");
        add(g, "action", Kind.STRING, Source.CLIENT_EVENT, RecordLevel.FULL, 12, "press/repeat/release");
        add(g, "button", Kind.INTEGER, Source.CLIENT_EVENT, RecordLevel.FULL, 8, "鼠标键 0/1/2");
        add(g, "modifiers", Kind.INTEGER, Source.CLIENT_EVENT, RecordLevel.FULL, 8, "修饰键位域");
        add(g, "held_ticks", Kind.INTEGER, Source.CLIENT_EVENT, RecordLevel.FULL, 9, "本次按下持续 tick（释放时填）");
        add(g, "dx", Kind.NUMBER, Source.CLIENT_EVENT, RecordLevel.FULL, 10, "鼠标水平增量（度）");
        add(g, "dy", Kind.NUMBER, Source.CLIENT_EVENT, RecordLevel.FULL, 10, "鼠标垂直增量（度）");
        add(g, "scroll", Kind.NUMBER, Source.CLIENT_EVENT, RecordLevel.FULL, 9, "滚轮增量");
        add(g, "hotbar_slot", Kind.INTEGER, Source.CLIENT_EVENT, RecordLevel.FULL, 8, "切换到 1-9 槽");
        add(g, "forward", Kind.NUMBER, Source.CLIENT_TICK, RecordLevel.FULL, 9, "每 tick 前进输入 -1..1");
        add(g, "strafe", Kind.NUMBER, Source.CLIENT_TICK, RecordLevel.FULL, 9, "每 tick 横移输入 -1..1");
        add(g, "jumping", Kind.BOOLEAN, Source.CLIENT_TICK, RecordLevel.FULL, 9, "本 tick 跳跃键");
        add(g, "sneak_key", Kind.BOOLEAN, Source.CLIENT_TICK, RecordLevel.FULL, 9, "本 tick 潜行键");
        add(g, "sprint_key", Kind.BOOLEAN, Source.CLIENT_TICK, RecordLevel.FULL, 9, "本 tick 疾跑键");
        add(g, "screen_open", Kind.STRING, Source.CLIENT_TICK, RecordLevel.FULL, 24, "当前界面类名（无则省略）");
        add(g, "source", Kind.STRING, Source.CLIENT_TICK, RecordLevel.FULL, 12, "human/agent，逐条标注输入来源");

        // ---- world events -----------------------------------------------------
        g = "block";
        add(g, "pos", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.MINIMAL, 26, "方块坐标");
        add(g, "previous", Kind.STRING, Source.SERVER_EVENT, RecordLevel.MINIMAL, 34, "变化前方块 id");
        add(g, "current", Kind.STRING, Source.SERVER_EVENT, RecordLevel.MINIMAL, 34, "变化后方块 id");
        add(g, "cause", Kind.STRING, Source.SERVER_EVENT, RecordLevel.MINIMAL, 20, "player/agent/explosion/fluid/other");
        add(g, "actor_uuid", Kind.STRING, Source.SERVER_EVENT, RecordLevel.MINIMAL, 38, "造成者 UUID（无则省略）");
        add(g, "actor_role", Kind.STRING, Source.SERVER_EVENT, RecordLevel.MINIMAL, 12, "human/agent");
        add(g, "tool", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.STANDARD, 90, "使用的工具摘要");
        add(g, "drop_items", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 120, "掉落物清单");
        add(g, "xp", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "掉落经验");

        g = "entity";
        add(g, "id", Kind.INTEGER, Source.SERVER_SCAN, RecordLevel.STANDARD, 8, "运行时实体 id");
        add(g, "uuid", Kind.STRING, Source.SERVER_SCAN, RecordLevel.STANDARD, 38, "稳定实体 UUID");
        add(g, "type", Kind.STRING, Source.SERVER_SCAN, RecordLevel.STANDARD, 32, "实体类型 id");
        add(g, "name", Kind.STRING, Source.SERVER_SCAN, RecordLevel.STANDARD, 24, "自定义名（无则省略）");
        add(g, "pos", Kind.VECTOR3, Source.SERVER_SCAN, RecordLevel.STANDARD, 34, "实体坐标");
        add(g, "velocity", Kind.VECTOR3, Source.SERVER_SCAN, RecordLevel.STANDARD, 34, "实体速度");
        add(g, "distance", Kind.NUMBER, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "与玩家距离");
        add(g, "health", Kind.NUMBER, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "血量（生物）");
        add(g, "hostile", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "是否 Enemy");
        add(g, "angry", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "中立生物是否被激怒");
        add(g, "targeting_player", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "是否以该玩家为目标");
        add(g, "chasing", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "目标为玩家且距离在缩小");
        add(g, "is_baby", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "幼年个体");
        add(g, "on_fire", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "是否着火");
        add(g, "item_id", Kind.STRING, Source.SERVER_SCAN, RecordLevel.STANDARD, 30, "掉落物物品 id");
        add(g, "item_count", Kind.INTEGER, Source.SERVER_SCAN, RecordLevel.STANDARD, 8, "掉落物数量");
        add(g, "age_ticks", Kind.INTEGER, Source.SERVER_SCAN, RecordLevel.STANDARD, 9, "掉落物存在 tick");
        add(g, "projectile_owner", Kind.STRING, Source.SERVER_SCAN, RecordLevel.FULL, 30, "投射物发射者");
        add(g, "in_block", Kind.BOOLEAN, Source.SERVER_SCAN, RecordLevel.FULL, 9, "投射物是否已嵌入方块");

        g = "explosion";
        add(g, "center", Kind.VECTOR3, Source.SERVER_EVENT, RecordLevel.FULL, 34, "爆炸中心");
        add(g, "power", Kind.NUMBER, Source.SERVER_EVENT, RecordLevel.FULL, 9, "爆炸强度");
        add(g, "source", Kind.STRING, Source.SERVER_EVENT, RecordLevel.FULL, 24, "creeper/tnt/bed/...");
        add(g, "affected_blocks", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.FULL, 8, "受影响方块数");
        add(g, "affected_entities", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.FULL, 8, "受影响实体数");

        g = "fluid";
        add(g, "fluid", Kind.STRING, Source.SERVER_EVENT, RecordLevel.FULL, 26, "water/lava");
        add(g, "level", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.FULL, 8, "流体等级");
        add(g, "source", Kind.BOOLEAN, Source.SERVER_EVENT, RecordLevel.FULL, 9, "是否源方块");

        // ---- interaction and outcomes ----------------------------------------
        g = "dig";
        add(g, "target", Kind.OBJECT, Source.SERVER_EVENT, RecordLevel.STANDARD, 26, "目标方块坐标");
        add(g, "block", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 34, "被挖方块 id");
        add(g, "duration_ticks", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "START→完成耗时");
        add(g, "completed", Kind.BOOLEAN, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "是否真正破坏");
        add(g, "drops", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 120, "掉落清单");

        g = "use";
        add(g, "item", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "使用的物品");
        add(g, "hand", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 10, "main/off");
        add(g, "duration_ticks", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "使用持续 tick");
        add(g, "finished", Kind.BOOLEAN, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "是否完成（吃完/拉满）");
        add(g, "result_item", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "结果物品（如牛奶桶）");

        g = "combat";
        add(g, "attacker", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "攻击者类型");
        add(g, "attacker_uuid", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 38, "攻击者 UUID");
        add(g, "victim", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "受击者类型");
        add(g, "damage", Kind.NUMBER, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "伤害量");
        add(g, "damage_type", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 32, "伤害类型 id");
        add(g, "blocked", Kind.NUMBER, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "被盾牌挡下的伤害");
        add(g, "health_after", Kind.NUMBER, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "结算后血量");
        add(g, "lethal", Kind.BOOLEAN, Source.SERVER_EVENT, RecordLevel.STANDARD, 9, "是否致死");

        g = "death";
        add(g, "message", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 60, "本地化死亡消息");
        add(g, "cause", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "伤害类型");
        add(g, "killer", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "击杀者");
        add(g, "pos", Kind.VECTOR3, Source.SERVER_EVENT, RecordLevel.STANDARD, 34, "死亡坐标");
        add(g, "dimension", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 30, "死亡维度");
        add(g, "drops", Kind.ARRAY, Source.SERVER_EVENT, RecordLevel.STANDARD, 300, "掉落清单");
        add(g, "score", Kind.INTEGER, Source.SERVER_EVENT, RecordLevel.STANDARD, 8, "死亡时分数");

        g = "advancement";
        add(g, "id", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 52, "进度 id");
        add(g, "title", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 34, "显示标题");
        add(g, "frame", Kind.STRING, Source.SERVER_EVENT, RecordLevel.STANDARD, 12, "task/goal/challenge");
        add(g, "milestone", Kind.BOOLEAN, Source.SERVER_EVENT, RecordLevel.STANDARD, 10, "是否可作为里程碑标签");

        // ---- agent-supplied ---------------------------------------------------
        g = "agent";
        add(g, "message_type", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 26, "原始 record_* 类型");
        add(g, "received_at_ms", Kind.INTEGER, Source.AGENT, RecordLevel.STANDARD, 14, "接收时刻");
        add(g, "task_run_id", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 40, "任务运行 id");
        add(g, "task.node_id", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 40, "任务图节点 id");
        add(g, "task.title", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 40, "节点标题");
        add(g, "task.state", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 14, "pending/active/verified/failed");
        add(g, "task.depends_on", Kind.ARRAY, Source.AGENT, RecordLevel.STANDARD, 60, "依赖节点");
        add(g, "task.progress", Kind.NUMBER, Source.AGENT, RecordLevel.STANDARD, 9, "节点进度 0..1");
        add(g, "decision.id", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 40, "决策 id");
        add(g, "decision.options", Kind.ARRAY, Source.AGENT, RecordLevel.STANDARD, 420, "候选项与各自打分");
        add(g, "decision.chosen", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 30, "最终选择");
        add(g, "decision.reason", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 60, "选择理由");
        add(g, "evidence.kind", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 24, "inventory/block/death/craft");
        add(g, "evidence.key", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 34, "证据键");
        add(g, "evidence.value", Kind.NULLABLE, Source.AGENT, RecordLevel.STANDARD, 24, "证据值");
        add(g, "evidence.verified", Kind.BOOLEAN, Source.AGENT, RecordLevel.STANDARD, 10, "服务端是否确认");
        add(g, "navigation.waypoints", Kind.ARRAY, Source.AGENT, RecordLevel.STANDARD, 380, "当前路径点");
        add(g, "navigation.index", Kind.INTEGER, Source.AGENT, RecordLevel.STANDARD, 8, "当前路径点序号");
        add(g, "navigation.remaining", Kind.NUMBER, Source.AGENT, RecordLevel.STANDARD, 9, "剩余距离");
        add(g, "navigation.detour", Kind.BOOLEAN, Source.AGENT, RecordLevel.STANDARD, 10, "是否绕路");
        add(g, "navigation.backend", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 20, "寻路后端");
        add(g, "patch.id", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 36, "策略补丁 id");
        add(g, "patch.applied", Kind.BOOLEAN, Source.AGENT, RecordLevel.STANDARD, 10, "是否采纳");
        add(g, "patch.diff", Kind.OBJECT, Source.AGENT, RecordLevel.STANDARD, 300, "补丁内容");
        add(g, "patch.model_suggestion", Kind.STRING, Source.AGENT, RecordLevel.STANDARD, 120, "模型建议");
        add(g, "budget.dispatches", Kind.INTEGER, Source.AGENT, RecordLevel.STANDARD, 9, "已派发动作数");
        add(g, "budget.remaining_ms", Kind.INTEGER, Source.AGENT, RecordLevel.STANDARD, 10, "剩余预算时间");
        add(g, "budget.limits", Kind.OBJECT, Source.AGENT, RecordLevel.STANDARD, 160, "各上限当前值");

        // ---- recorder meta ----------------------------------------------------
        g = "record";
        add(g, "schema", Kind.INTEGER, Source.RECORDER, RecordLevel.MINIMAL, 8, "行格式版本");
        add(g, "seq", Kind.INTEGER, Source.RECORDER, RecordLevel.MINIMAL, 12, "单调序号，用于缺口检测");
        add(g, "t_wall_ms", Kind.INTEGER, Source.RECORDER, RecordLevel.MINIMAL, 14, "写盘墙钟");
        add(g, "t_mono_ns", Kind.INTEGER, Source.RECORDER, RecordLevel.MINIMAL, 16, "单调时钟，抗系统时间跳变");
        add(g, "session", Kind.STRING, Source.RECORDER, RecordLevel.MINIMAL, 26, "会话 id");
        add(g, "world_id", Kind.STRING, Source.RECORDER, RecordLevel.MINIMAL, 30, "世界/存档 id");
        add(g, "world_name", Kind.STRING, Source.RECORDER, RecordLevel.MINIMAL, 24, "世界显示名");
        add(g, "source", Kind.STRING, Source.RECORDER, RecordLevel.MINIMAL, 12, "human/agent/mixed");
        add(g, "level", Kind.STRING, Source.RECORDER, RecordLevel.MINIMAL, 12, "minimal/standard/full");
        add(g, "dropped", Kind.INTEGER, Source.RECORDER, RecordLevel.MINIMAL, 9, "本行前被环形缓冲丢弃的条数");
    }

    public static List<RecordField> all() {
        return Collections.unmodifiableList(FIELDS);
    }

    public static Set<String> groups() {
        Set<String> groups = new LinkedHashSet<>();
        for (RecordField field : FIELDS) groups.add(field.group);
        return groups;
    }

    public static List<RecordField> fieldsOf(String group) {
        List<RecordField> result = new ArrayList<>();
        for (RecordField field : FIELDS) {
            if (field.group.equals(group)) result.add(field);
        }
        return result;
    }

    /** Total fields at or below a tier; used by the docs and the report. */
    public static int countAt(RecordLevel level) {
        int total = 0;
        for (RecordField field : FIELDS) {
            if (level.includes(field.level)) total += 1;
        }
        return total;
    }

    /** Sum of per-field byte estimates at a tier (one snapshot, not per second). */
    public static int bytesAt(RecordLevel level) {
        int total = 0;
        for (RecordField field : FIELDS) {
            if (level.includes(field.level)) total += field.bytes;
        }
        return total;
    }

}
