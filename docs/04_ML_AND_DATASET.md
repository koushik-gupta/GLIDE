# 04 — ML Strategy and Dataset
## Machine Learning Pipeline, Model Selection, Training, and Dataset Specification

> **Document class: future-phase design baseline.** No dataset/training pipeline is represented as implemented by this document. Consult the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md) for current evidence. Phase 0 documentation review was closed on 2026-10-28.

**Status:** 📋 PLANNED (Phase 10–12)  
**Last updated:** 2026-10-04  
**Audience:** AI/ML Engineers, Researchers  
**Related docs:** [03_GESTURE_ENGINE](./03_GESTURE_ENGINE.md) · [07_RESEARCH_AND_UX](./07_RESEARCH_AND_UX.md)

> **Important:** Do NOT start the ML work before Phase 10 (dataset collection) is complete.  
> Building an ML model before collecting data is building on sand.

---

## 1. Decision: When to Use ML

The rule-based classifier (Phase 4) is acceptable for MVP. ML is introduced only when:

| Condition | Threshold |
|---|---|
| Rule-based fails on user-independent test data | >15% error rate |
| Vocabulary needs gestures rule-based can't distinguish | Any such gesture required |
| Dataset is available | ≥500 samples per class, ≥20 participants |

**If the rule-based classifier meets the ≤15% error rate threshold on user-independent data in EXPERIMENT A, it is retained for V1.**

This decision is documented as ADR-002 in [SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md).

---

## 2. Why ML Outperforms Rules at Scale

From the 2022–2023 HCI literature:

| Factor | Rule-Based | ML Classifier |
|---|---|---|
| Accuracy (simple gestures) | ≥90% controlled | ≥90% controlled |
| Accuracy (variable hand angle) | Poor (10–40% degradation) | Good (5–10% degradation) |
| Accuracy (left-hand vs right-hand) | Requires explicit code for each | Generalises from training data |
| Scalability to >8 gestures | Exponentially complex | Scales linearly with data |
| Temporal/dynamic gestures | Requires explicit state code | LSTM handles naturally |
| Transparency | High (auditable rules) | Low (black box) |
| Data requirement | Zero | High (≥500 samples/class) |

---

## 3. Model Architecture Candidates

### 3.1 Input Feature Vector

All models receive the same 63-float normalised feature vector:
- 21 landmarks × 3 coordinates (x, y, z)
- Normalised: wrist at origin, palm_size = 1.0
- For temporal models: a sequence of N frames → (N, 63) tensor

### 3.2 Candidate Architectures

| Model | Input Shape | Parameters | Inference | Expected Accuracy | Best For |
|---|---|---|---|---|---|
| SVM (RBF kernel) | (63,) | ~10KB | <1ms | 85–92% | Baseline comparison |
| Logistic Regression | (63,) | ~1KB | <0.5ms | 80–88% | Sanity check only |
| MLP — 2 layers, 128 units | (63,) | ~50KB | <2ms | 90–95% | Static gestures |
| CNN on landmark grid | (21, 3) | ~200KB | ~5ms | 92–97% | Static gestures |
| LSTM | (10, 63) | ~500KB | ~10ms | 94–98% | Dynamic/temporal gestures |
| Transformer (small, 2 head) | (10, 63) | ~2MB | ~15ms | 95–99% | Overkill for 8 gestures |

**Recommended path:**
1. Train MLP first — good trade-off for static gestures
2. Train LSTM for the two dynamic gestures (`THREE_FINGER_SWIPE`, `TWO_FINGER_SCROLL`)
3. Combine if necessary: MLP for static, LSTM for dynamic
4. Export winner to ONNX

**Do NOT use a Transformer.** It is overkill for 10 classes of hand gestures. The added complexity and latency are unjustified.

---

## 4. Training Pipeline

```
1. RAW DATA
   Normalised landmark CSVs from the dataset collector tool
   (tools/dataset_collector.py — built in Phase 10)

2. PREPROCESSING
   a. Verify feature schema version (normalised_63f_v1)
   b. Remove samples with palm_size < 0.01 (degenerate detections)
   c. Drop samples with MediaPipe confidence < 0.7

3. AUGMENTATION (applied to training split only, never val/test)
   a. Gaussian noise on landmarks: σ = 0.005
   b. Random scale: palm_size × U(0.9, 1.1)
   c. Random rotation (in 2D image plane): θ ~ U(-15°, +15°)
   d. Horizontal flip with handedness label swap (augment left-hand data from right-hand)
   Note: Do NOT augment by arbitrary 3D rotation — 
         the z-coordinate from monocular MediaPipe is noisy and unreliable

4. TRAIN/VAL/TEST SPLIT (user-independent — CRITICAL)
   Split by participant_id, NOT by random frame shuffling
   Participants 1–14 → training set
   Participants 15–17 → validation set
   Participants 18–20 → test set
   Rationale: prevents data leakage — same person's gestures in both train and test
              makes the test set a true user-independent evaluation

5. TRAINING
   Framework: PyTorch (preferred) or scikit-learn for SVM baseline
   Loss: CrossEntropyLoss with class weight balancing
   Optimiser: Adam, lr=0.001, weight_decay=1e-4
   Scheduler: ReduceLROnPlateau (patience=5, factor=0.5)
   Early stopping: patience=10 epochs, monitor val_accuracy
   Epochs: max 200 (early stopping will fire sooner)

6. EVALUATION (on test set — only run ONCE per model version)
   Metrics:
     - Per-class precision, recall, F1
     - Confusion matrix
     - Overall accuracy
     - Inference latency (on minimum spec hardware: i5-8th gen)
   Report format: Markdown + PNG confusion matrix heat map

7. EXPORT
   PyTorch → ONNX (via torch.onnx.export, opset_version=17)
   TensorFlow → ONNX (via tf2onnx)
   Verify ONNX output matches PyTorch output within 1e-5 tolerance

8. ONNX RUNTIME INTEGRATION
   In ai/src/classifier_ml.py:
     import onnxruntime as ort
     session = ort.InferenceSession("ai/models/mlp_v1.0.onnx")
     output = session.run(None, {"input": feature_vector.reshape(1, 63)})[0]
     predicted_class = int(np.argmax(output))
     confidence = float(softmax(output)[0][predicted_class])

9. A/B TEST (Experiment A — see 07_RESEARCH_AND_UX.md)
   Compare rule-based vs. ONNX ML classifier on the held-out test set
   Statistical test: McNemar's test on paired frame-level predictions
   Decision: if ML shows ≥15% absolute improvement → replace rule-based in production
```

---

## 5. Model Versioning

Every trained model must be versioned. Versions are immutable once evaluated.

### 5.1 Version Naming Convention

```
{model_type}_v{major}.{minor}.onnx
Examples:
  svm_v1.0.onnx          — SVM baseline, first version
  mlp_v1.0.onnx          — MLP, first version
  mlp_v1.2.onnx          — MLP, hyperparameter tuned
  lstm_v1.0.onnx         — LSTM for dynamic gestures
```

### 5.2 Required Files per Model Version

```
ai/models/
  mlp_v1.0/
    model.onnx                    ← the model
    model.onnx.sha256             ← checksum of model.onnx
    training_config.json          ← hyperparameters used
    evaluation_report.md          ← metrics, confusion matrix (text)
    confusion_matrix.png          ← confusion matrix heatmap
    dataset_version.txt           ← "gestures_ds_v0.1"
    feature_schema_version.txt    ← "normalised_63f_v1"
```

### 5.3 Model Registry (ai/models/registry.json)

```json
{
  "production": "mlp_v1.0",
  "models": {
    "svm_v1.0":   {"type": "svm",  "accuracy": 0.891, "eval_date": "2026-12-01"},
    "mlp_v1.0":   {"type": "mlp",  "accuracy": 0.951, "eval_date": "2026-12-15"},
    "lstm_v1.0":  {"type": "lstm", "accuracy": 0.964, "eval_date": "2026-12-20"}
  }
}
```

---

## 6. Dataset Specification

### 6.1 Gesture Classes

| Class ID | Name | Notes |
|---|---|---|
| 0 | NONE | Capture: no hand visible + ambiguous poses |
| 1 | POINT | Index only up, others curled |
| 2 | PINCH | Thumb and index tip <2cm apart |
| 3 | TWO_FINGER_SCROLL | Index + middle up, others curled |
| 4 | THREE_FINGER_SWIPE | Index + middle + ring up |
| 5 | FIST | All fingers curled |
| 6 | PEACE_SIGN | Index + middle up, ring + pinky + thumb tucked |
| 7 | THUMBS_UP | Thumb up, all others curled |
| 8 | THUMBS_DOWN | Thumb down, all others curled |
| 9 | OPEN_PALM | All five fingers extended |

### 6.2 Collection Dimensions

| Dimension | Specification | Rationale |
|---|---|---|
| Participants | ≥20 | Minimum for user-independent split |
| Skin tone distribution | ≥8 distinct tones (Fitzpatrick scale) | Avoids bias in MediaPipe detection rates |
| Handedness | Left and right collected separately | Separate handedness flag in labels |
| Samples per class per participant | 50 repetitions | Enough for per-class stats |
| Total target | 10 × 20 × 50 = 10,000 samples | Minimum; 20,000 preferred |
| Webcam models | ≥2 (integrated laptop + external USB) | Camera model variation |
| Lighting conditions | Bright >300 lux, Normal 100–300 lux, Dim <100 lux | Environmental robustness |
| Camera distance | 40cm, 70cm, 100cm | Distance invariance |
| Background | Clean (solid colour) + cluttered (real room) | Occlusion robustness |

### 6.3 CSV Format (One Row Per Frame)

```csv
participant_id, session_id, gesture_class, lighting_condition, distance_cm, background, handedness, frame_timestamp_ms, lm_0_x, lm_0_y, lm_0_z, lm_1_x, lm_1_y, lm_1_z, ..., lm_20_x, lm_20_y, lm_20_z
```

- `gesture_class`: integer 0–9 (class IDs above)
- `lighting_condition`: "bright" | "normal" | "dim"
- `distance_cm`: 40 | 70 | 100
- `background`: "clean" | "cluttered"
- `handedness`: "right" | "left"
- `lm_N_x/y/z`: normalised landmark coordinates (63 floats total, wrist-origin, palm-scale)

### 6.4 Dataset Collection Tool (tools/dataset_collector.py) — Phase 10

The dataset collector tool must:
1. Display a full-screen gesture prompt (image + text): "Make this gesture → [image]"
2. Show a 3-second countdown before recording begins
3. Record N=50 frames of landmark data
4. Save to CSV with all metadata columns
5. Advance to the next gesture automatically
6. Log which participant/session/conditions this run represents

```
Session flow:
  Enter participant ID → Select lighting condition → Select distance →
  For each gesture (0–9):
    Show prompt → 3s countdown → Record 50 frames → Auto-advance
  → Write CSV to data/raw/participant_{id}_session_{session_id}.csv
  → Append to data/all_sessions_raw.csv
```

### 6.5 Data Split Implementation

```python
import pandas as pd
from sklearn.model_selection import GroupShuffleSplit

df = pd.read_csv("data/all_sessions_normalised.csv")

# Split by participant_id (groups), NOT random shuffle
splitter = GroupShuffleSplit(test_size=0.15, n_splits=1, random_state=42)
train_val_idx, test_idx = next(splitter.split(df, groups=df["participant_id"]))
df_train_val = df.iloc[train_val_idx]
df_test = df.iloc[test_idx]

# Second split: train vs val from the train_val set
splitter2 = GroupShuffleSplit(test_size=0.15/(0.70+0.15), n_splits=1, random_state=42)
train_idx, val_idx = next(splitter2.split(df_train_val, groups=df_train_val["participant_id"]))
df_train = df_train_val.iloc[train_idx]
df_val = df_train_val.iloc[val_idx]
```

> **Critical:** Never use `train_test_split(random_state=X)` on this dataset without `groups`. That would leak participant data across splits and make evaluation meaningless.

### 6.6 Privacy Rules

- No video frames stored — only normalised landmark coordinates
- No identifying information — participant ID is an opaque integer
- Participants must sign a consent form stating: data is stored locally, used only for model training, not shared externally
- Dataset is NOT publicly released without a separate ethics review
- The dataset directory (`data/`) is listed in `.gitignore` and never committed to the repository

---

## 7. Experiment A: Rule-Based vs. ML Classifier

Full experiment protocol is documented in [RESEARCH_AND_UX.md §4](./07_RESEARCH_AND_UX.md).

**Summary:**
- **Hypothesis:** MLP trained on user-independent test set outperforms rule-based classifier by ≥15%
- **Test set:** Phase 10 dataset, participants 18–20 only
- **Statistical test:** McNemar's test on paired per-frame predictions
- **Decision rule:** If ML advantage is ≥15% AND statistically significant (p < 0.05) → replace rule-based

---

## 8. ONNX Runtime Integration

The Python AI layer already lists `onnxruntime` as a commented-out dependency. To activate:

```python
# ai/src/classifier_ml.py
import numpy as np
import onnxruntime as ort
from pathlib import Path
from .gesture_types import GestureType

class MLClassifier:
    def __init__(self, model_path: Path):
        self._session = ort.InferenceSession(str(model_path))
        self._input_name = self._session.get_inputs()[0].name

    def classify(self, normalised_landmarks: list[float]) -> tuple[GestureType, float]:
        """
        Returns (gesture_type, confidence).
        normalised_landmarks: 63 floats (21 landmarks × 3 coordinates)
        """
        x = np.array(normalised_landmarks, dtype=np.float32).reshape(1, 63)
        output = self._session.run(None, {self._input_name: x})[0]  # shape: (1, 10)
        probs = softmax(output[0])
        class_id = int(np.argmax(probs))
        confidence = float(probs[class_id])
        return GestureType(class_id), confidence

def softmax(x: np.ndarray) -> np.ndarray:
    e_x = np.exp(x - np.max(x))
    return e_x / e_x.sum()
```

---

*Document 04 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Hand-first multimodal direction (2026-10-30)

The dataset and classifier plan in this file is specifically for **hand gesture recognition**. It must not be broadened into a multimodal biometric dataset.

- Keep the existing hand-landmark labels, gesture classes, participant-grouped splits and consent requirements for hand-gesture ML.
- Gaze is a separate calibrated pointer-estimation problem. It needs its own non-identifying calibration/validation measurements (e.g. gaze samples and screen targets), not new wink/blink action classes in the hand classifier.
- Voice is a separate local speech-to-command subsystem. Evaluate recognition engines and command parsing independently; do not collect voiceprints or add raw audio/transcripts to the hand dataset.
- Eye-blink/wink command detection is not part of the current product scope. The older EAR/wink experiments can remain in the repository as historical research material, but must not be wired into the active product path.
- Voice intent must be a narrow deterministic allow-list, not an ML model that translates arbitrary speech into actions.

This separation protects model validity, privacy and the project's hand-first identity. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).
