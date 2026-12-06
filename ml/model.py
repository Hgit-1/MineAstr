"""Multi-task scorer network for the MineAstr survival policy candidate ranking.

The model never decides *what is allowed*; it ranks candidates the rule already
produced.  Two heads matter at decision time, plus two diagnostic heads:

* ``preference``   -- over the 8 horizontal walk candidates, triad-trained only on
  steps where the bot actually moved.  This is the ranking the JS scorer returns.
* ``hold``         -- state-only probability that the right move is "do not walk".
  Reported separately because the rule, not the model, owns the walk/stay call.
* ``tactic``       -- macro op the rules should prefer next.
* ``value``        -- probability the chosen step ends in a verified receipt.

Why the split: 40% of the recorded decisions are "stay put" (crafting, mining in
place, waiting).  A single 9-way head collapses onto that majority and then
cannot rank at all.  Conditioning the walk head on real moves keeps the metric
honest and gives the agent a usable ordering.

The network stays tiny (a few thousand parameters) so the exported JSON can be
evaluated by a pure-JS forward pass inside the Node agent with no native deps.
"""

from __future__ import annotations

import torch
from torch import nn

import feature_spec as spec


class ScorerNet(nn.Module):
    def __init__(self, state_dim: int = spec.STATE_DIM,
                 candidate_dim: int = spec.CANDIDATE_DIM,
                 hidden: int = 64,
                 tactic_dim: int = spec.TACTIC_DIM):
        super().__init__()
        self.state_dim = state_dim
        self.candidate_dim = candidate_dim
        self.hidden = hidden
        self.state_trunk = nn.Sequential(
            nn.Linear(state_dim, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden), nn.ReLU(),
        )
        self.pair = nn.Sequential(
            nn.Linear(hidden + candidate_dim, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden // 2), nn.ReLU(),
        )
        self.preference_head = nn.Linear(hidden // 2, 1)
        self.hold_head = nn.Linear(hidden, 1)
        self.tactic_head = nn.Linear(hidden, tactic_dim)
        self.value_head = nn.Linear(hidden // 2, 1)
        self.displacement_head = nn.Linear(hidden // 2, 1)

    def forward(self, state: torch.Tensor, candidates: torch.Tensor) -> dict:
        """``state`` [B, S]; ``candidates`` [B, K, C] -> per-candidate scores."""
        encoded = self.state_trunk(state)                              # [B, H]
        batch, count = candidates.shape[0], candidates.shape[1]
        expanded = encoded.unsqueeze(1).expand(batch, count, self.hidden)
        fused = self.pair(torch.cat([expanded, candidates], dim=-1))   # [B, K, H/2]
        return {
            "preference": self.preference_head(fused).squeeze(-1),          # [B, K]
            "hold": torch.sigmoid(self.hold_head(encoded)).squeeze(-1),      # [B]
            "tactic": self.tactic_head(encoded),                           # [B, 8]
            "value": torch.sigmoid(self.value_head(fused)).squeeze(-1),     # [B, K]
            "displacement": self.displacement_head(fused).squeeze(-1),      # [B, K]
        }

    def num_parameters(self) -> int:
        return sum(p.numel() for p in self.parameters())
