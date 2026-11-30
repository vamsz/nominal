# Autonomy data

Turn test runs into labeled, curated datasets for training and evaluating autonomy, with lineage from every sample
back to the raw file it came from.

**For:** autonomy and perception engineers, and data curators.

## Concepts

| Term | Meaning |
|---|---|
| Label schema | The set of labels a program uses (for example *takeoff, hover, GPS dropout, obstacle avoided*), defined once per program |
| Segment | A labeled time window on a run: label, start, end, note, status |
| Review | A segment is a draft until a reviewer approves or rejects it |
| Dataset | A curated set of approved segments, locked with a manifest |

## 1. Define the label schema

**Programs → (program) → Autonomy → Add schema**, with the labels your team agrees on. A shared vocabulary is what
makes segments from different engineers comparable.

## 2. Label segments

Open a run in the Autonomy Data Studio:

- **Label segment**: pick a label, select the window on the plot, add a note.
- **Auto-propose**: REDline detects phases and events in the data and proposes draft segments. Detectors cover PX4
  navigation state, climb and descent; J1939 braking and overspeed; STANAG 4609 target lock; static fire burn.

Proposals are drafts. Nothing enters a dataset without review.

## 3. Review

A second engineer **Approve**s or **Reject**s each segment. Only approved segments can be curated.

## 4. Curate and export

Create a dataset from approved segments across runs. Creating it **locks** those segments and writes an immutable
manifest: every segment, its run, its window, and the SHA-256 of the run's raw file.

**Export JSON** or **Export JSONL** slices the actual samples to each segment's window, with the manifest. A model
trained on the export can always be traced back: dataset, segment, run, raw file checksum.

## Planned

Parquet and ROS 2 bag exports are on the roadmap.
