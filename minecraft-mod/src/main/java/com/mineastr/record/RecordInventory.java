package com.mineastr.record;

import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/**
 * Inventory fingerprinting and delta extraction, independent of Minecraft.
 *
 * <p>The recorder emits a full snapshot only when the fingerprint changes, and a
 * per-slot delta for each change. Keeping the logic here (over a plain
 * {@link ItemView}) means the diff rules are tested without a running game, and
 * the collector only has to map an {@code ItemStack} onto an {@code ItemView}.</p>
 */
public final class RecordInventory {

    /** A slot's contents in the minimal form the recorder needs. */
    public record ItemView(String id, int count, int damage, int maxDamage,
            String enchantments, String customName) {

        public ItemView {
            id = id == null ? "" : id;
            enchantments = enchantments == null ? "" : enchantments;
        }

        public boolean empty() {
            return id.isEmpty() || count <= 0;
        }

        public String fingerprint() {
            if (empty()) return "-";
            return id + 'x' + count + '/' + damage + '/' + maxDamage + (enchantments.isEmpty() ? "" : "e" + enchantments)
                    + (customName.isEmpty() ? "" : "n" + customName);
        }
    }

    /** One slot transition. */
    public record Delta(int slot, String kind, ItemView before, ItemView after) {
        public String wireKind() {
            return kind;
        }
    }

    public static final String ADD = "add";
    public static final String REMOVE = "remove";
    public static final String REPLACE = "replace";
    public static final String COUNT = "count";

    private RecordInventory() {
    }

    /**
     * Order-sensitive fingerprint over every slot. Order matters because the
     * slot index is part of the identity a delta refers to; two inventories with
     * the same items in swapped slots are different states for the recorder.
     */
    public static String fingerprint(List<ItemView> slots) {
        StringBuilder builder = new StringBuilder(Math.max(16, slots.size() * 12));
        for (int index = 0; index < slots.size(); index++) {
            String fingerprint = slots.get(index).fingerprint();
            if ("-".equals(fingerprint)) continue;
            builder.append(index).append(':').append(fingerprint).append(';');
        }
        return Integer.toHexString(builder.toString().hashCode()) + "-" + builder.length();
    }

    /**
     * Slot-by-slot diff. A change from one item to another is {@code replace},
     * not remove+add, so a consumer can attribute the event to one slot.
     */
    public static List<Delta> diff(List<ItemView> before, List<ItemView> after) {
        int size = Math.max(before.size(), after.size());
        List<Delta> deltas = new ArrayList<>();
        for (int slot = 0; slot < size; slot++) {
            ItemView previous = slot < before.size() ? before.get(slot) : null;
            ItemView current = slot < after.size() ? after.get(slot) : null;
            if (previous == null) previous = new ItemView("", 0, 0, 0, "", "");
            if (current == null) current = new ItemView("", 0, 0, 0, "", "");
            if (previous.fingerprint().equals(current.fingerprint())) continue;
            String kind;
            if (previous.empty() && !current.empty()) {
                kind = ADD;
            } else if (!previous.empty() && current.empty()) {
                kind = REMOVE;
            } else if (previous.id().equals(current.id())) {
                kind = COUNT;
            } else {
                kind = REPLACE;
            }
            deltas.add(new Delta(slot, kind, previous.empty() ? null : previous,
                    current.empty() ? null : current));
        }
        return deltas;
    }

    /** Human-readable summary of a delta, used in logs and tests. */
    public static String describe(Delta delta) {
        String before = delta.before() == null ? "empty" : delta.before().id() + "x" + delta.before().count();
        String after = delta.after() == null ? "empty" : delta.after().id() + "x" + delta.after().count();
        return "slot " + delta.slot() + ": " + before + " -> " + after + " (" + delta.kind() + ")";
    }

    /** Sum of item counts by id; used by the exporter to build inventory features. */
    public static java.util.Map<String, Integer> counts(List<ItemView> slots) {
        java.util.Map<String, Integer> counts = new java.util.LinkedHashMap<>();
        for (ItemView view : slots) {
            if (view.empty()) continue;
            counts.merge(view.id(), view.count(), Integer::sum);
        }
        return counts;
    }

    /** True when the two views describe the same item ignoring stack size. */
    public static boolean sameItem(ItemView left, ItemView right) {
        if (left == null || right == null) return false;
        return Objects.equals(left.id(), right.id())
                && left.damage() == right.damage()
                && Objects.equals(left.enchantments(), right.enchantments());
    }
}
