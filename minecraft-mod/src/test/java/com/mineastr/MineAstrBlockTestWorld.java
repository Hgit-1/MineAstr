package com.mineastr;

import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.material.FluidState;
import net.neoforged.fml.loading.LoadingModList;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Function;

/** A standalone grid of real 1.21.1 block states. No server, client or game window. */
final class MineAstrBlockTestWorld implements BlockGetter {
    static void registries() {
        SharedConstants.tryDetectVersion();
        if (LoadingModList.get() == null) LoadingModList.of(List.of(), List.of(), List.of(), List.of(), Map.of());
        Bootstrap.bootStrap();
    }
    private final Map<BlockPos, BlockState> changes = new HashMap<>();
    private final Function<BlockPos, BlockState> terrain;
    MineAstrBlockTestWorld(Function<BlockPos,BlockState> terrain) { this.terrain = terrain; }
    void set(BlockPos p, BlockState state) { changes.put(p.immutable(), state); }
    @Override public BlockState getBlockState(BlockPos p) { return changes.containsKey(p) ? changes.get(p) : terrain.apply(p); }
    @Override public BlockEntity getBlockEntity(BlockPos p) { return null; }
    @Override public FluidState getFluidState(BlockPos p) { return getBlockState(p).getFluidState(); }
    @Override public int getMinBuildHeight() { return -64; }
    @Override public int getHeight() { return 384; }
}
