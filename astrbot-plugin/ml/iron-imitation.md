# Iron pickaxe imitation baseline

This experiment uses human demonstrations to learn which high-level action to choose from the current inventory. It does not learn mouse input, navigation, or ore discovery. Existing MineAstr skills execute actions and check server evidence.

## Train and evaluate

Run from the plugin worktree with Python and NumPy installed. Use the raw numbered JSONL segments from the NeoForge recorder, not the exported `.rrd` playback file.

```sh
python3 ml/train_iron_policy.py /path/to/mineastr/recordings --out runtime-state/iron-imitation
python3 -m unittest discover -s tests -p 'test_iron_policy.py' -v
```

The trainer admits completed human sessions that start with an empty inventory, have no dropped events, and include a crafted iron pickaxe. It uses inventory observed before each event as input and stops the example sequence at the first iron pickaxe. The smelting recorder emits on output pickup, so those examples use the most recent raw-iron-bearing inventory snapshot within 90 seconds as a proxy for the earlier smelting decision.

`evaluation.json` evaluates each world using a policy fit on the other worlds. `weights.json` is a separate policy fit on all accepted training worlds. Do not use those worlds as an independent in-game test for those weights. Keep several new world seeds fixed and compare policy on and off on fresh copies of each world. Count successes only when the live server reports the iron pickaxe in the bot's inventory; also record elapsed time and whether the model changed any action.

## Enable the experiment

Set `MINEASTR_IRON_POLICY` to the absolute path of `weights.json` in the plugin or driver process. When the field is unset, the normal rule planner runs. A missing or invalid file falls back to the normal rule planner in the plugin.

The model can only change one decision: when the bot has a stone pickaxe and no coal or charcoal, the rule planner has selected a verified iron-ore action, and a verified coal-ore action is also available, the model can choose coal first. All other decisions remain with the existing planner. A successful run without a model-selected action cannot show that learning helped.

## First results

The first dataset had two worlds and 77 examples. On held-out worlds, the model matched 49 of 77 demonstrated actions as its first choice, versus 19 of 77 for predicting the training fold's most common action. It missed all five raw-iron mining examples and both iron-pickaxe crafting examples as first choices. In the two coal-versus-iron examples with a stone pickaxe and no fuel, the model matched both demonstrations by choosing coal, the same as a fixed coal-first rule. The recordings did not capture whether both targets were available.

Round 122 used a fresh local world (seed `-4498200882173217957`) and an empty starting inventory. At 170.38 seconds, the bot exhausted its terrain survey attempts without finding harvestable materials. The driver stopped at 195.54 seconds. The run reached no inventory milestone and never entered the stage where the model can choose between ores. This run tests the complete setup but does not measure the model's effect.

The current recordings omit what the player could see or reach when deciding. To train the stages that failed, collect local observations paired with decisions, including changes of direction, failed attempts and recovery. Hold out complete worlds and compare the learned policy with the unmodified planner and simple fixed choices.
