"""Validate public UCI fields and call the project's preprocessing function."""
import importlib.util
import os
import re
import sys
from functools import cache
from pathlib import Path

import pandas as pd

NUMBERS = {
    "time_in_hospital": ("Số ngày nằm viện", 1, 14),
    "num_lab_procedures": ("Số xét nghiệm", 1, 132),
    "num_procedures": ("Số thủ thuật", 0, 6),
    "num_medications": ("Số loại thuốc", 1, 81),
    "number_diagnoses": ("Số chẩn đoán", 1, 16),
    "number_inpatient": ("Số lượt nội trú trước đó", 0, 21),
    "number_emergency": ("Số lượt cấp cứu trước đó", 0, 76),
    "number_outpatient": ("Số lượt ngoại trú trước đó", 0, 42),
}
CATEGORIES = {
    "age": ("Nhóm tuổi", tuple(f"[{age}-{age + 10})" for age in range(0, 100, 10))),
    "gender": ("Giới tính", ("Female", "Male")),
    "admission_source_id": ("Nguồn nhập viện", tuple("1 2 3 4 5 6 7 8 9 10 11 13 14 17 20 22 25".split())),
    "medical_specialty": ("Chuyên khoa", tuple(("? AllergyandImmunology Anesthesiology Anesthesiology-Pediatric "
        "Cardiology Cardiology-Pediatric DCPTEAM Dentistry Dermatology Emergency/Trauma Endocrinology "
        "Endocrinology-Metabolism Family/GeneralPractice Gastroenterology Gynecology Hematology Hematology/Oncology "
        "Hospitalist InfectiousDiseases InternalMedicine Nephrology Neurology Neurophysiology "
        "Obsterics&Gynecology-GynecologicOnco Obstetrics ObstetricsandGynecology Oncology Ophthalmology Orthopedics "
        "Orthopedics-Reconstructive Osteopath Otolaryngology OutreachServices Pathology Pediatrics "
        "Pediatrics-AllergyandImmunology Pediatrics-CriticalCare Pediatrics-EmergencyMedicine Pediatrics-Endocrinology "
        "Pediatrics-Hematology-Oncology Pediatrics-InfectiousDiseases Pediatrics-Neurology Pediatrics-Pulmonology "
        "Perinatology PhysicalMedicineandRehabilitation PhysicianNotFound Podiatry Proctology Psychiatry "
        "Psychiatry-Addictive Psychiatry-Child/Adolescent Psychology Pulmonology Radiologist Radiology Resident "
        "Rheumatology Speech SportsMedicine Surgeon Surgery Surgery-Cardiovascular Surgery-Cardiovascular/Thoracic "
        "Surgery-Colon&Rectal Surgery-General Surgery-Maxillofacial Surgery-Neuro Surgery-Pediatric Surgery-Plastic "
        "Surgery-PlasticwithinHeadandNeck Surgery-Thoracic Surgery-Vascular SurgicalSpecialty Urology").split())),
    "payer_code": ("Mã bên chi trả", tuple("? BC CH CM CP DM FR HM MC MD MP OG OT PO SI SP UN WC".split())),
    "max_glu_serum": ("Đường huyết", ("None", "Norm", ">200", ">300")),
    "A1Cresult": ("Kết quả HbA1c", ("None", "Norm", ">7", ">8")),
    "insulin": ("Thay đổi insulin", ("No", "Steady", "Up", "Down")),
    "change": ("Thay đổi thuốc", ("No", "Ch")),
    "diabetesMed": ("Thuốc tiểu đường", ("Yes", "No")),
}
# UCI dataset_diabetes/IDs_mapping.csv, admission_source_id.
SOURCES = {
    "1": "Bác sĩ giới thiệu", "2": "Phòng khám giới thiệu", "3": "Tổ chức HMO giới thiệu",
    "4": "Chuyển từ bệnh viện", "5": "Chuyển từ cơ sở điều dưỡng chuyên môn",
    "6": "Chuyển từ cơ sở y tế khác", "7": "Khoa cấp cứu", "8": "Tòa án hoặc cơ quan thực thi pháp luật",
    "9": "Không có thông tin", "10": "Chuyển từ bệnh viện Critical Access Hospital",
    "11": "Sinh thường", "13": "Trẻ sơ sinh mắc bệnh", "14": "Sinh ngoài cơ sở y tế",
    "17": "Thiếu dữ liệu", "20": "Chưa ánh xạ", "22": "Chuyển nội trú cùng cơ sở, tách hồ sơ thanh toán",
    "25": "Chuyển từ trung tâm phẫu thuật ngoại trú",
}
OPTION_LABELS = {
    "?": "Không rõ (?)", "None": "Chưa đo", "Norm": "Bình thường", "Female": "Nữ", "Male": "Nam",
    "Down": "Giảm liều", "Up": "Tăng liều", "Steady": "Giữ nguyên liều", "Ch": "Có thay đổi",
    "No": "Không", "Yes": "Có", "InternalMedicine": "Nội tổng quát", "Cardiology": "Tim mạch",
    "Family/GeneralPractice": "Y học gia đình / Đa khoa", "Emergency/Trauma": "Cấp cứu / Chấn thương",
    "Surgery-General": "Ngoại tổng quát", "Nephrology": "Thận học", "Orthopedics": "Chỉnh hình",
    "Endocrinology": "Nội tiết", "Pediatrics": "Nhi khoa", "Neurology": "Thần kinh",
    "Pulmonology": "Hô hấp", "Gastroenterology": "Tiêu hóa", "Oncology": "Ung bướu",
    "Psychiatry": "Tâm thần", "Urology": "Tiết niệu", "MC": "Medicare (MC)", "MD": "Medicaid (MD)",
}


def option_label(name, value):
    if name == "age":
        age = int(value[1:].split("-")[0])
        return f"{age}–{age + 9} tuổi"
    if name == "admission_source_id":
        return f"{SOURCES[value]} ({value})"
    if name == "insulin" and value == "No":
        return "Không dùng"
    return OPTION_LABELS.get(value, value)


DIAGNOSIS = ("Mã chẩn đoán chính", re.compile(r"(?:\d{1,3}(?:\.\d{1,2})?|[VE]\d{1,3}(?:\.\d{1,2})?|\?)"))
SAMPLE = {
    "age": "[60-70)", "gender": "Female", "admission_source_id": "7",
    "medical_specialty": "InternalMedicine", "diag_1": "250.6", "payer_code": "MC",
    "max_glu_serum": "None", "A1Cresult": "None", "insulin": "Down", "change": "Ch", "diabetesMed": "Yes",
    "time_in_hospital": "6", "num_lab_procedures": "54", "num_procedures": "1",
    "num_medications": "13", "number_diagnoses": "7", "number_inpatient": "0",
    "number_emergency": "0", "number_outpatient": "0",
}


class InvalidRecord(ValueError):
    def __init__(self, errors):
        super().__init__("Hồ sơ có trường cần sửa.")
        self.errors = errors


@cache
def upstream():
    parent = Path(__file__).resolve().parents[1]
    repos = [os.getenv("MLOPS_REPO")] if os.getenv("MLOPS_REPO") else [parent / "MLOps-paas-system", parent / "MLOps-nids-system"]
    scripts = [Path(repo) / "models/diabetes-logreg/scripts/prepare_diabetes_data.py" for repo in repos]
    script = next((path for path in scripts if path.is_file()), None)
    if script is None:
        raise RuntimeError("Đặt MLOPS_REPO tới thư mục mã nguồn MLOps.")
    spec = importlib.util.spec_from_file_location("diabetes_prepare", script)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def transform(record):
    clean, errors = {}, {}
    for key, (_, low, high) in NUMBERS.items():
        value = record.get(key)
        raw = "" if value is None else str(value).strip()
        if not raw:
            errors[key] = "Bắt buộc."
        elif not re.fullmatch(r"[0-9]{1,3}", raw):
            errors[key] = "Nhập số nguyên không âm."
        elif not low <= int(raw) <= high:
            errors[key] = f"Nhập giá trị từ {low} đến {high}."
        else:
            clean[key] = int(raw)
    for key, (_, allowed) in CATEGORIES.items():
        value = record.get(key)
        raw = "" if value is None else str(value).strip()
        if raw in allowed:
            clean[key] = int(raw) if key == "admission_source_id" else raw
        else:
            errors[key] = "Chọn một mức trong danh sách." if raw else "Bắt buộc."
    diagnosis = str(record.get("diag_1", "")).strip().upper()
    if not DIAGNOSIS[1].fullmatch(diagnosis):
        errors["diag_1"] = "Nhập mã ICD-9, ví dụ 250.02, hoặc ? nếu thiếu."
    if errors:
        raise InvalidRecord(errors)
    clean["diag_1"] = diagnosis
    # The dataset helper also derives a label. The placeholder never leaves this call.
    result = upstream().preprocess_uci_diabetes_data(
        pd.DataFrame([{**clean, "patient_nbr": 0, "readmitted": "NO"}])
    )
    return result.loc[:, upstream().FEATURE_ORDER].iloc[0].to_dict()
