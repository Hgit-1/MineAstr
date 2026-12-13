"""Small multi-task network for the PVE fight/retreat/idle decision.

Shape::

    values+mask (STATE_DIM = 80)
        -> Linear(80, 96) ReLU
        -> Linear(96, 96) ReLU
        -> Linear(96, 48) ReLU          ("trunk", shared)
             |-> action head   Linear(48, 3)     softmax over attack/retreat/keep_working
             |-> damage head   Linear(48, 1)     sigmoid, expected hp lost in 3 s

Parameter count with the defaults: 80*96+96 + 96*96+96 + 96*48+48 + 48*3+3
+ 48*1+1 = 7680 + 9312 + 4656 + 147 + 49 = **21,844**, well under the 50k budget.

Why so small: it has to run as a plain-JS forward pass inside the Node agent with
no native dependency, and it must not out-parameterise ~5k training samples from a
generator with a handful of independent factors.
"""

from __future__ import annotations

import torch
from torch import nn

import spec


class PveNet(nn.Module):
    def __init__(self, state_dim: int = spec.STATE_DIM, hidden: int = 96,
                 action_dim: int = spec.ACTION_DIM):
        super().__init__()
        self.state_dim = state_dim
        self.action_dim = action_dim
        self.trunk = nn.Sequential(
            nn.Linear(state_dim, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden // 2), nn.ReLU(),
        )
        self.action_head = nn.Linear(hidden // 2, action_dim)
        self.damage_head = nn.Linear(hidden // 2, 1)

    def forward(self, state: torch.Tensor) -> dict:
        encoded = self.trunk(state)
        return {
            "logits": self.action_head(encoded),
            "damage": torch.sigmoid(self.damage_head(encoded)).squeeze(-1),
            "hidden": encoded,
        }

    def num_parameters(self) -> int:
        return sum(parameter.numel() for parameter in self.parameters())


def parameter_budget() -> int:
    return PveNet().num_parameters()
