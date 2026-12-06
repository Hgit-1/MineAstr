# 附录 A：逐次派发全表

时间以该轮第一次派发为 0。数据源为各存档的 `data/mineastr/agent/tasks.json`。

字段：`结果` 是台账 `state`；`备注` 标出被取消、失败、>2 s 的间隙、同类连发。


#### round 71（534.63 s，95 次派发）

| # | 相对开始 s | 动作 | 时长 s | 结果 | 备注 |
|---:|---:|---|---:|---|---|
| 1 | 0.00 | `dig_block` | 3.24 | completed |  |
| 2 | 3.61 | `collect_items` | 4.17 | completed |  |
| 3 | 8.05 | `craft` | 0.14 | completed |  |
| 4 | 8.56 | `craft` | 0.14 | completed | 同类连发 |
| 5 | 9.71 | `dig_block` | 3.14 | completed |  |
| 6 | 14.16 | `craft` | 0.14 | completed |  |
| 7 | 15.33 | `dig_block` | 3.24 | completed |  |
| 8 | 18.92 | `collect_items` | 0.49 | completed |  |
| 9 | 20.27 | `craft` | 0.14 | completed |  |
| 10 | 21.40 | `place_block` | 0.13 | completed |  |
| 11 | 22.47 | `craft` | 0.13 | completed |  |
| 12 | 22.99 | `craft` | 0.14 | completed | 同类连发 |
| 13 | 24.12 | `dig_block` | 5.68 | completed |  |
| 14 | 30.06 | `collect_items` | 2.08 | completed |  |
| 15 | 33.01 | `craft` | 0.14 | completed |  |
| 16 | 34.11 | `craft` | 0.14 | completed | 同类连发 |
| 17 | 35.20 | `soil_staircase` | 2.65 | completed |  |
| 18 | 38.59 | `dig_block` | 1.38 | completed |  |
| 19 | 40.39 | `collect_items` | 0.52 | completed |  |
| 20 | 41.81 | `dig_block` | 0.00 | failed | 失败；不能挖掉原路台阶的支撑方块 |
| 21 | 42.65 | `stair_exit` | 1.00 | completed |  |
| 22 | 44.26 | `survey_terrain` | 2.04 | completed |  |
| 23 | 46.94 | `soil_staircase` | 6.62 | completed |  |
| 24 | 54.19 | `dig_block` | 1.37 | completed |  |
| 25 | 55.97 | `collect_items` | 1.05 | completed |  |
| 26 | 57.97 | `dig_block` | 0.00 | failed | 失败；不能挖掉原路台阶的支撑方块 |
| 27 | 58.82 | `stair_exit` | 1.25 | completed |  |
| 28 | 60.77 | `dig_block` | 1.96 | completed |  |
| 29 | 63.08 | `collect_items` | 1.14 | completed |  |
| 30 | 65.24 | `place_block` | 0.14 | completed |  |
| 31 | 66.34 | `craft` | 0.13 | completed |  |
| 32 | 67.50 | `dig_block` | 0.84 | completed |  |
| 33 | 69.64 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 34 | 70.50 | `survey_terrain` | 15.68 | completed |  |
| 35 | 86.94 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 36 | 87.80 | `survey_terrain` | 38.68 | completed |  |
| 37 | 127.20 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 38 | 128.07 | `mine_descent` | 60.46 | canceled | **被取消** |
| 39 | 189.30 | `mine_descent` | 31.72 | completed | 同类连发 |
| 40 | 221.75 | `stair_exit` | 18.05 | completed |  |
| 41 | 240.51 | `survey_terrain` | 3.35 | completed |  |
| 42 | 244.48 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 43 | 245.33 | `survey_terrain` | 4.28 | completed |  |
| 44 | 250.35 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 45 | 251.18 | `survey_terrain` | 2.84 | completed |  |
| 46 | 254.59 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 47 | 255.41 | `mine_descent` | 29.40 | completed |  |
| 48 | 285.48 | `stair_exit` | 4.76 | completed |  |
| 49 | 290.89 | `survey_terrain` | 2.73 | completed |  |
| 50 | 294.36 | `dig_block` | 3.23 | completed |  |
| 51 | 297.95 | `collect_items` | 3.64 | completed |  |
| 52 | 302.06 | `craft` | 0.13 | completed |  |
| 53 | 302.58 | `craft` | 0.13 | completed | 同类连发 |
| 54 | 303.78 | `place_block` | 0.13 | completed |  |
| 55 | 304.89 | `craft` | 0.14 | completed |  |
| 56 | 305.41 | `craft` | 0.12 | completed | 同类连发 |
| 57 | 306.51 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 58 | 307.38 | `survey_terrain` | 2.81 | completed |  |
| 59 | 310.89 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 60 | 311.76 | `survey_terrain` | 3.43 | completed |  |
| 61 | 315.89 | `dig_block` | 1.38 | completed |  |
| 62 | 317.67 | `collect_items` | 0.65 | completed |  |
| 63 | 319.28 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 64 | 320.14 | `mine_descent` | 60.40 | canceled | **被取消** |
| 65 | 381.31 | `mine_descent` | 42.06 | completed | 同类连发 |
| 66 | 423.99 | `dig_block` | 1.36 | completed |  |
| 67 | 425.77 | `collect_items` | 4.88 | completed |  |
| 68 | 431.65 | `dig_block` | 1.27 | completed |  |
| 69 | 433.18 | `collect_items` | 4.12 | completed |  |
| 70 | 438.30 | `stair_exit` | 19.00 | completed |  |
| 71 | 457.90 | `craft` | 0.13 | completed |  |
| 72 | 458.41 | `craft` | 0.13 | completed | 同类连发 |
| 73 | 459.58 | `place_block` | 0.13 | completed |  |
| 74 | 460.69 | `craft` | 0.13 | completed |  |
| 75 | 461.86 | `place_block` | 0.13 | completed |  |
| 76 | 463.05 | `furnace_process` | 10.43 | completed |  |
| 77 | 474.34 | `survey_terrain` | 5.91 | completed |  |
| 78 | 480.92 | `dig_block` | 3.68 | completed |  |
| 79 | 485.00 | `collect_items` | 0.98 | completed |  |
| 80 | 486.32 | `craft` | 0.14 | completed |  |
| 81 | 486.83 | `craft` | 0.13 | completed | 同类连发 |
| 82 | 487.99 | `place_block` | 0.14 | completed |  |
| 83 | 489.06 | `craft` | 0.14 | completed |  |
| 84 | 490.24 | `dig_block` | 3.14 | completed |  |
| 85 | 493.83 | `collect_items` | 0.59 | completed |  |
| 86 | 495.41 | `craft` | 0.14 | completed |  |
| 87 | 496.57 | `place_block` | 0.14 | completed |  |
| 88 | 497.74 | `furnace_process` | 10.45 | completed |  |
| 89 | 509.15 | `furnace_process` | 10.45 | completed | 同类连发 |
| 90 | 520.55 | `dig_block` | 3.24 | completed |  |
| 91 | 524.13 | `collect_items` | 4.91 | completed |  |
| 92 | 529.49 | `craft` | 0.14 | completed |  |
| 93 | 530.01 | `craft` | 0.13 | completed | 同类连发 |
| 94 | 531.18 | `place_block` | 0.14 | completed |  |
| 95 | 532.28 | `craft` | 0.14 | completed |  |

#### round 72（295.94 s，65 次派发）

| # | 相对开始 s | 动作 | 时长 s | 结果 | 备注 |
|---:|---:|---|---:|---|---|
| 1 | 0.00 | `dig_block` | 4.05 | completed |  |
| 2 | 4.38 | `collect_items` | 4.86 | failed | 失败；未拾取到 spruce_log：服务端未确认拾取 |
| 3 | 9.96 | `dig_block` | 3.12 | completed |  |
| 4 | 13.55 | `collect_items` | 0.56 | completed |  |
| 5 | 14.57 | `craft` | 0.13 | completed |  |
| 6 | 15.09 | `craft` | 0.12 | completed | 同类连发 |
| 7 | 16.27 | `dig_block` | 4.07 | completed |  |
| 8 | 20.64 | `collect_items` | 0.81 | completed |  |
| 9 | 22.49 | `craft` | 0.13 | completed |  |
| 10 | 23.60 | `dig_block` | 3.63 | completed |  |
| 11 | 27.70 | `collect_items` | 1.61 | completed |  |
| 12 | 30.35 | `craft` | 0.12 | completed |  |
| 13 | 31.53 | `place_block` | 0.13 | completed |  |
| 14 | 32.64 | `craft` | 0.13 | completed |  |
| 15 | 33.16 | `craft` | 0.13 | completed | 同类连发 |
| 16 | 34.26 | `craft` | 0.13 | completed | 同类连发 |
| 17 | 35.37 | `craft` | 0.13 | completed | 同类连发 |
| 18 | 36.52 | `dig_block` | 1.37 | completed |  |
| 19 | 38.32 | `collect_items` | 1.29 | completed |  |
| 20 | 40.49 | `dig_block` | 1.28 | completed |  |
| 21 | 42.03 | `collect_items` | 0.98 | completed |  |
| 22 | 43.98 | `dig_block` | 1.27 | completed |  |
| 23 | 45.52 | `collect_items` | 0.34 | completed |  |
| 24 | 46.94 | `place_block` | 0.13 | completed |  |
| 25 | 48.05 | `craft` | 0.13 | completed |  |
| 26 | 49.21 | `dig_block` | 0.83 | completed |  |
| 27 | 51.34 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 28 | 52.20 | `survey_terrain` | 4.22 | completed |  |
| 29 | 57.15 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 30 | 57.98 | `survey_terrain` | 2.87 | completed |  |
| 31 | 61.41 | `cave_enter` | 0.01 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 32 | 62.23 | `mine_descent` | 60.26 | canceled | **被取消** |
| 33 | 123.28 | `mine_descent` | 26.62 | completed | 同类连发 |
| 34 | 150.55 | `stair_exit` | 16.50 | completed |  |
| 35 | 167.64 | `survey_terrain` | 3.02 | completed |  |
| 36 | 171.41 | `dig_block` | 1.68 | completed |  |
| 37 | 173.45 | `collect_items` | 0.93 | completed |  |
| 38 | 175.37 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 39 | 176.24 | `survey_terrain` | 3.11 | completed |  |
| 40 | 179.97 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 41 | 180.84 | `survey_terrain` | 2.92 | completed |  |
| 42 | 184.45 | `dig_block` | 3.47 | completed |  |
| 43 | 188.28 | `collect_items` | 0.92 | completed |  |
| 44 | 190.15 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 附近没有安全可达且能进入的可见矿洞 nearest=-1 |
| 45 | 191.02 | `mine_descent` | 19.24 | completed |  |
| 46 | 210.92 | `dig_block` | 1.37 | completed |  |
| 47 | 212.71 | `collect_items` | 4.88 | completed |  |
| 48 | 218.62 | `dig_block` | 1.27 | completed |  |
| 49 | 220.16 | `collect_items` | 0.28 | completed |  |
| 50 | 221.47 | `stair_exit` | 4.22 | completed |  |
| 51 | 226.46 | `explore` | 3.15 | completed |  |
| 52 | 230.39 | `explore` | 3.07 | completed | 同类连发 |
| 53 | 234.14 | `explore` | 4.46 | completed | 同类连发 |
| 54 | 239.34 | `explore` | 3.21 | completed | 同类连发 |
| 55 | 243.29 | `explore` | 3.12 | completed | 同类连发 |
| 56 | 247.11 | `dig_block` | 3.53 | completed |  |
| 57 | 250.94 | `collect_items` | 4.14 | completed |  |
| 58 | 255.54 | `craft` | 0.13 | completed |  |
| 59 | 256.06 | `craft` | 0.13 | completed | 同类连发 |
| 60 | 257.22 | `place_block` | 0.13 | completed |  |
| 61 | 258.32 | `craft` | 0.13 | completed |  |
| 62 | 259.50 | `place_block` | 0.13 | completed |  |
| 63 | 260.67 | `furnace_process` | 31.36 | completed |  |
| 64 | 293.00 | `craft` | 0.13 | completed |  |
| 65 | 293.52 | `craft` | 0.14 | completed | 同类连发 |

#### round 96（415.64 s，44 次派发）

| # | 相对开始 s | 动作 | 时长 s | 结果 | 备注 |
|---:|---:|---|---:|---|---|
| 1 | 0.00 | `survey_terrain` | 4.59 | completed |  |
| 2 | 5.21 | `survey_terrain` | 3.38 | completed | 同类连发 |
| 3 | 9.35 | `survey_terrain` | 3.60 | completed | 同类连发 |
| 4 | 13.61 | `survey_terrain` | 3.24 | completed | 同类连发 |
| 5 | 17.61 | `survey_terrain` | 2.67 | completed | 同类连发 |
| 6 | 21.11 | `survey_terrain` | 1.92 | completed | 同类连发 |
| 7 | 23.90 | `dig_block` | 18.55 | completed |  |
| 8 | 42.77 | `collect_items` | 8.90 | completed |  |
| 9 | 51.97 | `craft` | 0.14 | completed |  |
| 10 | 52.49 | `craft` | 0.13 | completed | 同类连发 |
| 11 | 53.74 | `dig_block` | 3.24 | completed |  |
| 12 | 57.33 | `collect_items` | 4.12 | completed |  |
| 13 | 62.57 | `craft` | 0.14 | completed |  |
| 14 | 64.53 | `dig_block` | 3.24 | completed |  |
| 15 | 68.12 | `collect_items` | 8.88 | completed |  |
| 16 | 78.02 | `craft` | 0.14 | completed |  |
| 17 | 79.21 | `place_block` | 0.10 | failed | 失败；原版交互未成功放置工作站 |
| 18 | 80.19 | `place_block` | 1.03 | completed | 同类连发 |
| 19 | 82.09 | `craft` | 0.14 | completed |  |
| 20 | 82.62 | `craft` | 0.14 | completed | 同类连发 |
| 21 | 83.83 | `dig_block` | 3.24 | completed |  |
| 22 | 87.43 | `collect_items` | 3.69 | completed |  |
| 23 | 92.16 | `craft` | 0.14 | completed |  |
| 24 | 93.30 | `craft` | 0.14 | completed | 同类连发 |
| 25 | 94.44 | `soil_staircase` | 9.34 | completed |  |
| 26 | 104.52 | `stair_exit` | 2.04 | completed |  |
| 27 | 107.19 | `survey_terrain` | 1.06 | completed |  |
| 28 | 108.97 | `dig_block` | 1.39 | completed |  |
| 29 | 110.78 | `collect_items` | 0.67 | completed |  |
| 30 | 112.53 | `dig_block` | 1.28 | completed |  |
| 31 | 114.08 | `collect_items` | 0.23 | completed |  |
| 32 | 115.28 | `dig_block` | 1.28 | completed |  |
| 33 | 116.83 | `collect_items` | 0.52 | completed |  |
| 34 | 118.33 | `place_block` | 0.12 | completed |  |
| 35 | 119.46 | `craft` | 0.12 | completed |  |
| 36 | 120.71 | `dig_block` | 0.84 | completed |  |
| 37 | 122.84 | `cave_enter` | 0.02 | failed | 失败；[cave:no_mouth] 这一扇区没有安全可达且能进入的可见矿洞 nearest=-1 sector=0 swee |
| 38 | 123.74 | `survey_terrain` | 2.62 | completed |  |
| 39 | 127.04 | `cave_enter` | 6.04 | failed | 失败；[cave:no_mouth] 这一扇区没有安全可达且能进入的可见矿洞 nearest=-1 sector=1 swee |
| 40 | 133.76 | `survey_terrain` | 2.93 | completed |  |
| 41 | 137.51 | `cave_enter` | 3.75 | failed | 失败；[cave:no_mouth] 这一扇区没有安全可达且能进入的可见矿洞 nearest=-1 sector=2 swee |
| 42 | 142.03 | `mine_descent` | 84.04 | completed |  |
| 43 | 226.65 | `mine_descent` | 128.65 | completed | 同类连发 |
| 44 | 355.96 | `stair_exit` | 33.52 | failed | 失败；来路已改变，拒绝强行返回 |

#### round 99（168.89 s，25 次派发）

| # | 相对开始 s | 动作 | 时长 s | 结果 | 备注 |
|---:|---:|---|---:|---|---|
| 1 | 0.00 | `survey_terrain` | 3.83 | completed |  |
| 2 | 4.65 | `survey_terrain` | 4.23 | completed | 同类连发 |
| 3 | 9.54 | `survey_terrain` | 6.84 | completed | 同类连发 |
| 4 | 17.10 | `survey_terrain` | 5.98 | completed | 同类连发 |
| 5 | 23.69 | `survey_terrain` | 4.97 | completed | 同类连发 |
| 6 | 29.50 | `dig_block` | 3.91 | completed |  |
| 7 | 33.90 | `collect_items` | 4.14 | completed |  |
| 8 | 38.36 | `craft` | 0.12 | completed |  |
| 9 | 38.90 | `craft` | 0.11 | completed | 同类连发 |
| 10 | 40.02 | `survey_terrain` | 3.79 | completed |  |
| 11 | 44.50 | `survey_terrain` | 3.35 | completed | 同类连发 |
| 12 | 48.47 | `survey_terrain` | 3.43 | completed | 同类连发 |
| 13 | 52.75 | `dig_block` | 3.21 | completed |  |
| 14 | 56.35 | `collect_items` | 4.38 | completed |  |
| 15 | 61.83 | `craft` | 0.12 | completed |  |
| 16 | 62.97 | `craft` | 0.12 | completed | 同类连发 |
| 17 | 64.17 | `place_block` | 0.13 | completed |  |
| 18 | 65.31 | `craft` | 0.13 | completed |  |
| 19 | 65.84 | `craft` | 0.14 | completed | 同类连发 |
| 20 | 67.85 | `dig_block` | 3.23 | completed |  |
| 21 | 71.47 | `collect_items` | 8.90 | completed |  |
| 22 | 81.25 | `craft` | 0.13 | completed |  |
| 23 | 82.39 | `craft` | 0.12 | completed | 同类连发 |
| 24 | 83.54 | `soil_staircase` | 10.66 | completed |  |
| 25 | 94.93 | `stair_exit` | 48.16 | failed | 失败；来路已改变，拒绝强行返回 |
