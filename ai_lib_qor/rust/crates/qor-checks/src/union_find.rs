//! Path-compressed Union-Find (Disjoint Set Union) + Macro->LEF inverted index grouping.
//!
//! Replaces the `O(N^2 * |M|)` pairwise set-intersection loop in Python `_lef_pairing.py`
//! with an `O(sum(|M_i|) * alpha(N))` linear-time connected-component partition.

use std::collections::{BTreeMap, HashMap, HashSet};

pub struct DisjointSet {
    parent: Vec<usize>,
    rank: Vec<u8>,
}

impl DisjointSet {
    pub fn new(n: usize) -> Self {
        Self {
            parent: (0..n).collect(),
            rank: vec![0; n],
        }
    }

    pub fn find(&mut self, mut x: usize) -> usize {
        while self.parent[x] != x {
            let p = self.parent[x];
            self.parent[x] = self.parent[p];
            x = p;
        }
        x
    }

    pub fn union(&mut self, a: usize, b: usize) {
        let ra = self.find(a);
        let rb = self.find(b);
        if ra == rb {
            return;
        }
        if self.rank[ra] < self.rank[rb] {
            self.parent[ra] = rb;
        } else if self.rank[ra] > self.rank[rb] {
            self.parent[rb] = ra;
        } else {
            self.parent[rb] = ra;
            self.rank[ra] += 1;
        }
    }
}

/// Partition `n` LEF candidates into connected components whenever two candidates share at least
/// one Macro name present in `target_cells`, preserving deterministic ascending index order.
pub fn group_indices_by_macro_overlap(
    candidate_macros: &[&HashSet<String>],
    target_cells: &HashSet<String>,
) -> Vec<Vec<usize>> {
    let n = candidate_macros.len();
    if n == 0 {
        return Vec::new();
    }
    if n == 1 {
        return vec![vec![0]];
    }

    let mut dsu = DisjointSet::new(n);
    // Inverted index: macro_name -> first candidate index that owns this macro (within target_cells).
    let mut owner_by_macro: HashMap<&str, usize> = HashMap::new();
    for (idx, macros) in candidate_macros.iter().enumerate() {
        for m in *macros {
            if !target_cells.contains(m) {
                continue;
            }
            if let Some(&first_idx) = owner_by_macro.get(m.as_str()) {
                dsu.union(first_idx, idx);
            } else {
                owner_by_macro.insert(m.as_str(), idx);
            }
        }
    }

    let mut groups_by_root: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
    for i in 0..n {
        let r = dsu.find(i);
        groups_by_root.entry(r).or_default().push(i);
    }
    let mut groups: Vec<Vec<usize>> = groups_by_root.into_values().collect();
    groups.sort_by_key(|g| g[0]);
    groups
}
