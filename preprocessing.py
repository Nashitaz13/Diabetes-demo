"""Standalone UCI Diabetes clinical preprocessing and patient-disjoint replay split.

Self-contained implementation of the Fairlearn clinical standardization used by
the Diabetes-Logreg model so the demo app has zero dependency on the MLOps-PaaS
repository source tree.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold

NUMERIC_FEATURES = [
    "time_in_hospital",
    "num_lab_procedures",
    "num_procedures",
    "num_medications",
    "number_diagnoses",
    "medicare",
    "medicaid",
    "had_emergency",
    "had_inpatient_days",
    "had_outpatient_days",
]

CATEGORICAL_FEATURES = [
    "gender",
    "age",
    "admission_source_id",
    "medical_specialty",
    "primary_diagnosis",
    "max_glu_serum",
    "A1Cresult",
    "insulin",
    "change",
    "diabetesMed",
]

FEATURE_ORDER = [
    "time_in_hospital",
    "num_lab_procedures",
    "num_procedures",
    "num_medications",
    "number_diagnoses",
    "gender",
    "age",
    "admission_source_id",
    "medical_specialty",
    "primary_diagnosis",
    "max_glu_serum",
    "A1Cresult",
    "insulin",
    "change",
    "diabetesMed",
    "medicare",
    "medicaid",
    "had_emergency",
    "had_inpatient_days",
    "had_outpatient_days",
]

TARGET_COLUMN = "Label"
POSITIVE_LABEL = "Readmission within 30 Days"
NEGATIVE_LABEL = "No Readmission within 30 Days"
PATIENT_ID_COLUMN = "patient_nbr"


def preprocess_uci_diabetes_data(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Apply clinical domain standardization to raw UCI diabetic_data.csv."""
    df = raw_df.copy()

    if "readmitted" not in df.columns:
        raise ValueError("Thiếu cột bắt buộc 'readmitted' trong tệp CSV.")
    if PATIENT_ID_COLUMN not in df.columns:
        raise ValueError(f"Thiếu cột bắt buộc '{PATIENT_ID_COLUMN}' trong tệp CSV.")

    df["readmit_30_days"] = (df["readmitted"].astype(str).str.strip() == "<30").astype(int)
    df[TARGET_COLUMN] = np.where(
        df["readmit_30_days"] == 1, POSITIVE_LABEL, NEGATIVE_LABEL
    )

    if "gender" in df.columns:
        df = df[df["gender"].astype(str).str.strip() != "Unknown/Invalid"].copy()
        df["gender"] = (
            df["gender"].replace({"?": "Missing"}).fillna("Missing").astype(str).str.strip()
        )

    if "age" in df.columns:
        df["age"] = df["age"].replace({"?": "Missing"}).fillna("Missing")
        df["age"] = df["age"].replace(
            ["[0-10)", "[10-20)", "[20-30)"], "30 years or younger"
        )
        df["age"] = df["age"].replace(
            ["[30-40)", "[40-50)", "[50-60)"], "30-60 years"
        )
        df["age"] = df["age"].replace(
            ["[60-70)", "[70-80)", "[80-90)", "[90-100)"], "Over 60 years"
        )

    if "admission_source_id" in df.columns:
        df["admission_source_id"] = df["admission_source_id"].replace(
            {1: "Referral", 2: "Referral", 3: "Referral", 7: "Emergency",
             "1": "Referral", "2": "Referral", "3": "Referral", "7": "Emergency"}
        )
        df["admission_source_id"] = df["admission_source_id"].apply(
            lambda x: x if x in ("Emergency", "Referral") else "Other"
        )

    if "medical_specialty" in df.columns:
        df["medical_specialty"] = (
            df["medical_specialty"].replace({"?": "Missing"}).fillna("Missing")
        )
        allowed_specialties = {
            "Missing",
            "InternalMedicine",
            "Emergency/Trauma",
            "Family/GeneralPractice",
            "Cardiology",
            "Surgery",
        }
        df["medical_specialty"] = df["medical_specialty"].apply(
            lambda x: x if x in allowed_specialties else "Other"
        )

    if "diag_1" in df.columns and "primary_diagnosis" not in df.columns:
        df["primary_diagnosis"] = df["diag_1"]

    if "primary_diagnosis" in df.columns:
        df["primary_diagnosis"] = (
            df["primary_diagnosis"].fillna("Other").astype(str).replace(
                regex={
                    "[7][1-3][0-9]": "Musculoskeletal Issues",
                    "250.*": "Diabetes",
                    "[4][6-9][0-9]|[5][0-1][0-9]|786": "Respiratory Issues",
                    "[5][8-9][0-9]|[6][0-2][0-9]|788": "Genitourinary Issues",
                }
            )
        )
        allowed_diagnoses = {
            "Respiratory Issues",
            "Diabetes",
            "Genitourinary Issues",
            "Musculoskeletal Issues",
        }
        df["primary_diagnosis"] = df["primary_diagnosis"].apply(
            lambda x: x if x in allowed_diagnoses else "Other"
        )

    payer_col = (
        df["payer_code"]
        if "payer_code" in df.columns
        else pd.Series(["Unknown"] * len(df), index=df.index)
    )
    df["medicare"] = (payer_col == "MC").astype(int)
    df["medicaid"] = (payer_col == "MD").astype(int)

    num_emerg = (
        pd.to_numeric(df["number_emergency"], errors="coerce").fillna(0)
        if "number_emergency" in df.columns
        else pd.Series([0] * len(df), index=df.index)
    )
    num_inpat = (
        pd.to_numeric(df["number_inpatient"], errors="coerce").fillna(0)
        if "number_inpatient" in df.columns
        else pd.Series([0] * len(df), index=df.index)
    )
    num_outpat = (
        pd.to_numeric(df["number_outpatient"], errors="coerce").fillna(0)
        if "number_outpatient" in df.columns
        else pd.Series([0] * len(df), index=df.index)
    )

    df["had_emergency"] = (num_emerg > 0).astype(int)
    df["had_inpatient_days"] = (num_inpat > 0).astype(int)
    df["had_outpatient_days"] = (num_outpat > 0).astype(int)

    for col in CATEGORICAL_FEATURES:
        if col not in df.columns:
            raise ValueError(f"Thiếu đặc trưng phân loại '{col}' sau khi tiền xử lý.")
        df[col] = (
            df[col]
            .replace({"?": "Missing", "None": "Missing", "": "Missing"})
            .fillna("Missing")
            .astype(str)
            .str.strip()
        )

    for col in NUMERIC_FEATURES:
        if col not in df.columns:
            raise ValueError(f"Thiếu đặc trưng số '{col}' sau khi tiền xử lý.")
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=NUMERIC_FEATURES).copy()
    for col in NUMERIC_FEATURES:
        df[col] = df[col].astype(int)

    return df


def calibration_partitions(df: pd.DataFrame, seed: int) -> dict[str, pd.DataFrame]:
    """Split preprocessed rows into 6 patient-disjoint folds and return named partitions."""
    splitter = StratifiedGroupKFold(n_splits=6, shuffle=True, random_state=seed)
    folds = [
        df.iloc[indices]
        for _, indices in splitter.split(df, df["readmit_30_days"], groups=df[PATIENT_ID_COLUMN])
    ]
    partitions = {
        "train": pd.concat(folds[:2]),
        "validation": folds[2],
        "calibration": folds[3],
        "report": folds[4],
        "replay": folds[5],
    }
    seen = set()
    for name, partition in partitions.items():
        patients = set(partition[PATIENT_ID_COLUMN])
        if seen & patients or set(partition["readmit_30_days"]) != {0, 1}:
            raise ValueError(
                f"Phân vùng '{name}' phải có đủ 2 nhãn (0/1) và không trùng mã bệnh nhân."
            )
        seen.update(patients)
    return partitions
