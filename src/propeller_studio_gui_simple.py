# PropSCAD Studio — генератор пропеллеров для 3D-печати и OpenSCAD

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


# =========================================================
# 1. ПУЛЬТ УПРАВЛЕНИЯ И ФУНКЦИИ КРИВЫХ ЛОПАСТИ
# =========================================================

# Ширина лопасти (хорда) от корня u=0 к концу u=1
def calc_chord(u, root_chord_mm, tip_chord_mm):
    blend = 0.65 * u + 0.35 * u * u
    base_chord = root_chord_mm * (1.0 - blend) + tip_chord_mm * blend

    if u > 0.90:
        inside = 1.0 - ((u - 0.90) / 0.105) ** 2
        if inside < 0.05:
            inside = 0.05
        tip_scale = math.sqrt(inside)
        if tip_scale < 0.22:
            tip_scale = 0.22
    else:
        tip_scale = 1.0

    return base_chord * tip_scale


# Относительная толщина профиля (в долях от хорды)
def calc_thickness(u, base_thickness_pct):
    return (base_thickness_pct / 100.0) * (1.0 - 0.35 * u)


# Угол крутки лопасти с ограничением у корня, чтобы край не вылезал за ступицу
def calc_twist(r_mm, pitch_mm, max_root_twist_deg):
    if r_mm < 1.0:
        r_safe = 1.0
    else:
        r_safe = r_mm

    raw_rad = math.atan(pitch_mm / (2.0 * math.pi * r_safe))
    max_rad = math.radians(max_root_twist_deg)

    if raw_rad <= max_rad:
        return raw_rad

    excess = raw_rad - max_rad
    return max_rad + 0.15 * math.tanh(excess / 0.35)


# Смещение сечения по стреловидности
def calc_sweep(r_mm, r_hub_mm, u, sweep_deg, rot_dir):
    span = r_mm - r_hub_mm
    if span < 0.0:
        span = 0.0
    return math.tan(math.radians(sweep_deg)) * span * u * rot_dir


# Наклон лопасти вперед/назад по оси Z
def calc_rake(r_mm, r_hub_mm, rake_deg):
    span = r_mm - r_hub_mm
    if span < 0.0:
        span = 0.0
    return math.tan(math.radians(rake_deg)) * span


# Все настройки программы, разбитые по 5 логическим группам
def make_default_config():
    cfg = {
        # Группа 1. Ступица
        "hub": {
            "outer_radius_mm": 8.5,
            "inner_radius_mm": 2.5,
            "height_mm": 10.5,
            "chamfer_mm": 0.8,
            "min_wall_thickness_mm": 2.5,
            "keyway_flat_mm": 0.0,
            "mounting_holes_count": 0,
            "mounting_holes_pcd_mm": 12.0,
            "mounting_holes_diameter_mm": 2.0,
        },
        # Группа 2. Геометрия лопасти
        "blade": {
            "num_blades": 3,
            "span_radius_mm": 63.5,
            "radial_sections": 22,
            "profile_points": 14,
            "base_profile": "NACA00XX",
            "pitch_mm": 114.0,
            "root_chord_mm": 15.5,
            "tip_chord_mm": 7.5,
            "base_thickness_pct": 11.5,
            "sweep_deg": 14.0,
            "rake_deg": 4.0,
            "direction": "CCW",
        },
        # Группа 3. Параметры кривых распределения
        "curves": {
            "max_root_twist_deg": 46.0,
        },
        # Группа 4. Усиление корня и стыка
        "root_strength": {
            "root_embed_depth_mm": 3.2,
            "transition_length_mm": 14.0,
            "fillet_radius_mm": 4.0,
            "fillet_profile": "concave_arc",
            "root_thickness_multiplier": 1.75,
            "root_chord_multiplier": 1.10,
            "fillet_sections": 10,
        },
        # Группа 5. Сборка, печать и отладка
        "build": {
            "fn": 48,
            "shrinkage_tolerance_mm": 0.15,
            "min_printable_thickness_mm": 0.8,
            "smooth_level": 0,
            "only_one_blade_for_test": False,
            "cross_section_for_joint_check": False,
            "enable_reinforcement": True,
        },
    }
    return cfg


CONTROL_PANEL = make_default_config()


# =========================================================
# 2. ПРЕСЕТЫ И СОХРАНЕНИЕ В JSON
# =========================================================

def get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def make_preset_config(
    num_blades,
    diameter_mm,
    pitch_mm,
    root_chord_mm,
    tip_chord_mm,
    thickness_pct,
    sweep_deg,
    rake_deg,
    hub_diameter_mm,
    hub_height_mm,
    shaft_diameter_mm,
    keyway_flat_mm,
    direction,
    embed_depth_mm,
    fillet_radius_mm,
):
    cfg = make_default_config()

    chamfer = hub_height_mm * 0.10
    if chamfer > 0.8:
        chamfer = 0.8

    min_wall = (hub_diameter_mm - shaft_diameter_mm) * 0.35
    if min_wall < 1.8:
        min_wall = 1.8

    trans_len = diameter_mm * 0.11
    if trans_len < 8.0:
        trans_len = 8.0

    cfg["hub"]["outer_radius_mm"] = hub_diameter_mm / 2.0
    cfg["hub"]["inner_radius_mm"] = shaft_diameter_mm / 2.0
    cfg["hub"]["height_mm"] = hub_height_mm
    cfg["hub"]["chamfer_mm"] = chamfer
    cfg["hub"]["min_wall_thickness_mm"] = min_wall
    cfg["hub"]["keyway_flat_mm"] = keyway_flat_mm

    cfg["blade"]["num_blades"] = num_blades
    cfg["blade"]["span_radius_mm"] = diameter_mm / 2.0
    cfg["blade"]["pitch_mm"] = pitch_mm
    cfg["blade"]["root_chord_mm"] = root_chord_mm
    cfg["blade"]["tip_chord_mm"] = tip_chord_mm
    cfg["blade"]["base_thickness_pct"] = thickness_pct
    cfg["blade"]["sweep_deg"] = sweep_deg
    cfg["blade"]["rake_deg"] = rake_deg
    cfg["blade"]["direction"] = direction

    cfg["root_strength"]["root_embed_depth_mm"] = embed_depth_mm
    cfg["root_strength"]["transition_length_mm"] = trans_len
    cfg["root_strength"]["fillet_radius_mm"] = fillet_radius_mm

    return cfg


def create_default_presets():
    presets = {}
    presets["FPV Racing 5045 — 3 лопасти"] = make_preset_config(
        3, 127.0, 114.0, 15.5, 7.5, 11.5, 14.0, 4.0, 17.0, 10.5, 5.0, 0.0, "CCW", 3.2, 4.0
    )
    presets["Cinewhoop 3020 — 5 лопастей"] = make_preset_config(
        5, 76.0, 51.0, 12.0, 9.5, 12.5, 8.0, 0.0, 14.0, 8.5, 5.0, 0.0, "CCW", 2.4, 2.8
    )
    presets["Long-Range 7035 — 2 лопасти"] = make_preset_config(
        2, 178.0, 89.0, 17.5, 6.5, 10.0, 10.0, 3.0, 18.0, 11.0, 5.0, 0.0, "CCW", 3.5, 4.5
    )
    presets["Морской винт — 4 лопасти"] = make_preset_config(
        4, 90.0, 85.0, 20.0, 13.0, 14.0, 24.0, 8.0, 21.0, 16.0, 6.0, 1.0, "CW", 4.0, 4.2
    )
    presets["Кулер 92мм — 7 лопастей"] = make_preset_config(
        7, 92.0, 64.0, 14.5, 11.5, 9.0, 22.0, 2.0, 30.0, 14.0, 4.0, 0.6, "CCW", 5.0, 3.5
    )
    presets["Тяжелый БПЛА 1260 — 3 лопасти"] = make_preset_config(
        3, 305.0, 152.0, 30.0, 12.0, 13.0, 12.0, 5.0, 32.0, 16.0, 8.0, 0.0, "CCW", 6.0, 6.5
    )
    return presets


DEFAULT_PRESETS = create_default_presets()


def copy_config(cfg):
    # Делаем простую копию вложенных словарей без модуля copy
    result = {}
    for group_name in cfg:
        group_dict = cfg[group_name]
        new_group = {}
        for key in group_dict:
            new_group[key] = group_dict[key]
        result[group_name] = new_group
    return result


def load_config_from_dict(data):
    cfg = make_default_config()

    if "hub" in data and isinstance(data["hub"], dict):
        for group_name in cfg:
            if group_name in data and isinstance(data[group_name], dict):
                src_group = data[group_name]
                dst_group = cfg[group_name]
                for key in dst_group:
                    if key in src_group:
                        dst_group[key] = src_group[key]
        return cfg

    # Поддержка старого плоского формата presets.json
    if "num_blades" in data:
        d_flat = float(data.get("d_shaft_flat_mm", 0.0))
        direction = str(data.get("direction", "CCW"))
        cfg = make_preset_config(
            int(data.get("num_blades", 3)),
            float(data.get("diameter_mm", 127.0)),
            float(data.get("pitch_mm", 114.0)),
            float(data.get("root_chord_mm", 15.5)),
            float(data.get("tip_chord_mm", 7.5)),
            float(data.get("blade_thickness_pct", 11.5)),
            float(data.get("sweep_deg", 14.0)),
            float(data.get("rake_deg", 4.0)),
            float(data.get("hub_diameter_mm", 17.0)),
            float(data.get("hub_height_mm", 10.5)),
            float(data.get("shaft_diameter_mm", 5.0)),
            d_flat,
            direction,
            3.2,
            4.0,
        )
        cfg["blade"]["radial_sections"] = int(data.get("radial_steps", 22))
        cfg["blade"]["profile_points"] = int(data.get("profile_pts", 14))
        cfg["build"]["fn"] = int(data.get("hub_fn", 48))

    return cfg


# =========================================================
# 3. РАСЧЕТ 3D-ГЕОМЕТРИИ ЛОПАСТИ, ГАЛТЕЛИ И СТУПИЦЫ
# =========================================================

def clamp_val(val, low, high):
    if val < low:
        return low
    if val > high:
        return high
    return val


def smoothstep(t):
    t = clamp_val(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def resolve_joint_params(cfg):
    hub = cfg["hub"]
    blade = cfg["blade"]
    rs = cfg["root_strength"]
    build = cfg["build"]

    tol = build["shrinkage_tolerance_mm"]
    if tol < 0.0:
        tol = 0.0

    r_shaft_eff = hub["inner_radius_mm"] + tol * 0.5
    if r_shaft_eff < 0.5:
        r_shaft_eff = 0.5

    r_hub_out = hub["outer_radius_mm"]
    if r_hub_out < r_shaft_eff + 1.8:
        r_hub_out = r_shaft_eff + 1.8

    r_tip = blade["span_radius_mm"]
    if r_tip < r_hub_out + 6.0:
        r_tip = r_hub_out + 6.0

    hub_h = hub["height_mm"]
    if hub_h < 3.5:
        hub_h = 3.5

    max_ch1 = hub_h * 0.28
    max_ch2 = (r_hub_out - r_shaft_eff) * 0.35
    chamfer = hub["chamfer_mm"]
    if chamfer < 0.0:
        chamfer = 0.0
    if chamfer > max_ch1:
        chamfer = max_ch1
    if chamfer > max_ch2:
        chamfer = max_ch2

    z_fillet_hub_limit = hub_h * 0.5 - chamfer - 0.15
    if z_fillet_hub_limit < 0.8:
        z_fillet_hub_limit = 0.8

    z_blade_hub_limit = z_fillet_hub_limit - 0.55
    if z_blade_hub_limit < 0.5:
        z_blade_hub_limit = 0.5

    if build["enable_reinforcement"]:
        min_collar = hub["min_wall_thickness_mm"] * 0.50
        half_wall = (r_hub_out - r_shaft_eff) * 0.50
        if min_collar > half_wall:
            min_collar = half_wall
        if min_collar < 1.0:
            min_collar = 1.0

        max_safe_embed = r_hub_out - (r_shaft_eff + min_collar)
        if max_safe_embed < 0.6:
            max_safe_embed = 0.6

        embed_depth = rs["root_embed_depth_mm"]
        if embed_depth < 0.8:
            embed_depth = 0.8
        if embed_depth > max_safe_embed:
            embed_depth = max_safe_embed

        r_blade_start = r_hub_out - embed_depth
        r_fillet_start = r_blade_start - 0.12
        if r_fillet_start < r_shaft_eff + 0.65:
            r_fillet_start = r_shaft_eff + 0.65

        fillet_len = rs["fillet_radius_mm"]
        if fillet_len < 0.8:
            fillet_len = 0.8
        max_fillet = (r_tip - r_hub_out) * 0.45
        if fillet_len > max_fillet:
            fillet_len = max_fillet

        transition_len = rs["transition_length_mm"]
        if transition_len < 2.0:
            transition_len = 2.0
        max_trans = (r_tip - r_hub_out) * 0.75
        if transition_len > max_trans:
            transition_len = max_trans
    else:
        embed_depth = (r_hub_out - r_shaft_eff) * 0.35
        if embed_depth < 0.3:
            embed_depth = 0.3
        if embed_depth > 0.8:
            embed_depth = 0.8
        r_blade_start = r_hub_out - embed_depth
        r_fillet_start = r_blade_start
        fillet_len = 0.0
        transition_len = 0.0

    if blade["direction"].upper() == "CW":
        rot_dir = -1.0
    else:
        rot_dir = 1.0

    jp = {
        "r_shaft_eff": r_shaft_eff,
        "r_hub_out": r_hub_out,
        "r_tip": r_tip,
        "r_blade_start": r_blade_start,
        "r_fillet_start": r_fillet_start,
        "r_fillet_end": r_hub_out + fillet_len,
        "hub_height": hub_h,
        "hub_chamfer": chamfer,
        "z_blade_hub_limit": z_blade_hub_limit,
        "z_fillet_hub_limit": z_fillet_hub_limit,
        "embed_depth": embed_depth,
        "transition_len": transition_len,
        "fillet_len": fillet_len,
        "rot_dir": rot_dir,
    }
    return jp


# Формула симметричного профиля NACA с небольшой толщиной кромки под FDM-сопло
def airfoil_thickness_naca(s, t_ratio):
    s = clamp_val(s, 0.0, 1.0)
    poly = (
        0.2969 * math.sqrt(s)
        - 0.1260 * s
        - 0.3516 * s * s
        + 0.2843 * s * s * s
        - 0.0920 * s * s * s * s
    )
    return 5.0 * t_ratio * poly


def fillet_flare_factor(s, profile):
    s = clamp_val(s, 0.0, 1.0)
    if profile == "linear_bevel":
        return 1.0 - s
    if profile == "cubic_flare":
        d = 1.0 - s
        return d * d * d
    inside = 2.0 * s - s * s
    if inside < 0.0:
        inside = 0.0
    return 1.0 - math.sqrt(inside)


# Считает одно кольцо профиля на радиусе r_nom (внутри ступицы прижимается к цилиндру)
def compute_blade_base_ring(cfg, jp, r_nom, n_pts):
    blade = cfg["blade"]
    curves = cfg["curves"]
    rs = cfg["root_strength"]
    build = cfg["build"]

    ring_len = 2 * n_pts
    span = jp["r_tip"] - jp["r_hub_out"]
    if span < 0.000001:
        span = 0.000001
    u_aero = clamp_val((r_nom - jp["r_hub_out"]) / span, 0.0, 1.0)

    base_chord = calc_chord(u_aero, blade["root_chord_mm"], blade["tip_chord_mm"])
    base_thick_ratio = calc_thickness(u_aero, blade["base_thickness_pct"])

    if build["enable_reinforcement"] and jp["transition_len"] > 0.0:
        dist_from_hub = r_nom - jp["r_hub_out"]
        if dist_from_hub <= 0.0:
            w = 1.0
        elif dist_from_hub >= jp["transition_len"]:
            w = 0.0
        else:
            w = 1.0 - smoothstep(dist_from_hub / jp["transition_len"])

        t_mult_cfg = rs["root_thickness_multiplier"]
        if t_mult_cfg < 1.0:
            t_mult_cfg = 1.0
        c_mult_cfg = rs["root_chord_multiplier"]
        if c_mult_cfg < 1.0:
            c_mult_cfg = 1.0

        thick_mult = 1.0 + (t_mult_cfg - 1.0) * w
        chord_mult = 1.0 + (c_mult_cfg - 1.0) * w
    else:
        w = 0.0
        thick_mult = 1.0
        chord_mult = 1.0

    chord = base_chord * chord_mult
    if chord < 1.0:
        chord = 1.0
    t_ratio = base_thick_ratio * thick_mult

    if build["min_printable_thickness_mm"] > 0.0 and u_aero < 0.92:
        min_t = build["min_printable_thickness_mm"] / chord
        if min_t > 0.36:
            min_t = 0.36
        if t_ratio < min_t:
            t_ratio = min_t

    r_for_twist = r_nom
    if r_for_twist < jp["r_hub_out"]:
        r_for_twist = jp["r_hub_out"]
    twist = calc_twist(r_for_twist, blade["pitch_mm"], curves["max_root_twist_deg"])
    sweep_off = calc_sweep(r_nom, jp["r_hub_out"], u_aero, blade["sweep_deg"], jp["rot_dir"])
    rake_off = calc_rake(r_nom, jp["r_hub_out"], blade["rake_deg"])

    cos_t = math.cos(twist)
    sin_t = math.sin(twist)

    yz_pts = []
    for k in range(ring_len):
        if k < n_pts:
            is_up = True
            s = k / float(n_pts)
        else:
            is_up = False
            s = 1.0 - (k - n_pts) / float(n_pts)

        yt = airfoil_thickness_naca(s, t_ratio)
        xl = (0.35 - s) * chord
        if is_up:
            zl = yt * chord
        else:
            zl = -yt * chord

        yr = (xl * cos_t - zl * sin_t) * jp["rot_dir"] + sweep_off
        zr = xl * sin_t + zl * cos_t + rake_off
        yz_pts.append((yr, zr))

    # Аккуратно вписываем корень в ширину сектора ступицы по Y
    max_y_safe = 0.72 * jp["r_hub_out"]
    max_abs_y = 0.0
    for i in range(len(yz_pts)):
        ay = abs(yz_pts[i][0])
        if ay > max_abs_y:
            max_abs_y = ay

    t_limit = jp["transition_len"]
    if t_limit < 2.0:
        t_limit = 2.0

    if max_abs_y > max_y_safe and r_nom < jp["r_hub_out"] + t_limit:
        y_fit = max_y_safe / max_abs_y
        if r_nom <= jp["r_hub_out"]:
            y_scale = y_fit
        else:
            alpha_y = smoothstep((r_nom - jp["r_hub_out"]) / t_limit)
            y_scale = y_fit + (1.0 - y_fit) * alpha_y

        new_yz = []
        for i in range(len(yz_pts)):
            new_yz.append((yz_pts[i][0] * y_scale, yz_pts[i][1]))
        yz_pts = new_yz

    # Вписываем корень по высоте Z в цилиндр ступицы
    max_abs_z = 0.0
    for i in range(len(yz_pts)):
        az = abs(yz_pts[i][1])
        if az > max_abs_z:
            max_abs_z = az

    if max_abs_z > jp["z_blade_hub_limit"] and build["enable_reinforcement"]:
        z_fit = jp["z_blade_hub_limit"] / max_abs_z
        z_scale = z_fit + (1.0 - z_fit) * (1.0 - w)
        if z_scale < 0.9999:
            new_yz = []
            for i in range(len(yz_pts)):
                new_yz.append((yz_pts[i][0], yz_pts[i][1] * z_scale))
            yz_pts = new_yz

    # Посадка на цилиндр ступицы и плавный выход на плоское радиальное сечение
    flatten_len = jp["fillet_len"] * 1.4
    if flatten_len < jp["transition_len"] * 0.7:
        flatten_len = jp["transition_len"] * 0.7
    if flatten_len < 2.5:
        flatten_len = 2.5

    if r_nom <= jp["r_hub_out"]:
        alpha_flat = 0.0
    elif r_nom >= jp["r_hub_out"] + flatten_len:
        alpha_flat = 1.0
    else:
        alpha_flat = smoothstep((r_nom - jp["r_hub_out"]) / flatten_len)

    ring_3d = []
    for i in range(len(yz_pts)):
        yr = yz_pts[i][0]
        zr = yz_pts[i][1]
        y_clamped = abs(yr)
        if y_clamped > 0.86 * r_nom:
            y_clamped = 0.86 * r_nom
        inside_r = r_nom * r_nom - y_clamped * y_clamped
        if inside_r < 0.25:
            inside_r = 0.25
        x_cyl = math.sqrt(inside_r)
        xr = (1.0 - alpha_flat) * x_cyl + alpha_flat * r_nom
        ring_3d.append((xr, yr, zr))

    return ring_3d


def calc_ring_outward_normals_yz(ring):
    n = len(ring)
    yc = 0.0
    zc = 0.0
    for i in range(n):
        yc = yc + ring[i][1]
        zc = zc + ring[i][2]
    yc = yc / n
    zc = zc / n

    normals = []
    for k in range(n):
        p_prev = ring[(k - 1) % n]
        p_curr = ring[k]
        p_next = ring[(k + 1) % n]
        dy = p_next[1] - p_prev[1]
        dz = p_next[2] - p_prev[2]
        length = math.hypot(dy, dz)
        if length == 0.0:
            length = 1.0
        ny = -dz / length
        nz = dy / length
        dot = (p_curr[1] - yc) * ny + (p_curr[2] - zc) * nz
        if dot < 0.0:
            ny = -ny
            nz = -nz
        normals.append((ny, nz))
    return normals


# Проверяем знак объема, чтобы при зеркалировании CW нормали не смотрели внутрь
def ensure_outward_winding(vertices, faces):
    signed_vol_6 = 0.0
    for i in range(len(faces)):
        i0 = faces[i][0]
        i1 = faces[i][1]
        i2 = faces[i][2]
        x0 = vertices[i0][0]
        y0 = vertices[i0][1]
        z0 = vertices[i0][2]
        x1 = vertices[i1][0]
        y1 = vertices[i1][1]
        z1 = vertices[i1][2]
        x2 = vertices[i2][0]
        y2 = vertices[i2][1]
        z2 = vertices[i2][2]
        signed_vol_6 = signed_vol_6 + (
            x0 * (y1 * z2 - z1 * y2)
            - y0 * (x1 * z2 - z1 * x2)
            + z0 * (x1 * y2 - y1 * x2)
        )

    if signed_vol_6 < 0.0:
        fixed = []
        for i in range(len(faces)):
            a = faces[i][0]
            b = faces[i][1]
            c = faces[i][2]
            fixed.append((a, c, b))
        return fixed
    return faces


def loft_rings_to_closed_mesh(rings):
    num_rings = len(rings)
    ring_len = len(rings[0])
    pts = []
    for i in range(num_rings):
        ring = rings[i]
        for k in range(ring_len):
            pts.append(ring[k])

    rx = 0.0
    ry = 0.0
    rz = 0.0
    tx = 0.0
    ty = 0.0
    tz = 0.0
    first_ring = rings[0]
    last_ring = rings[num_rings - 1]
    for k in range(ring_len):
        rx = rx + first_ring[k][0]
        ry = ry + first_ring[k][1]
        rz = rz + first_ring[k][2]
        tx = tx + last_ring[k][0]
        ty = ty + last_ring[k][1]
        tz = tz + last_ring[k][2]

    root_idx = len(pts)
    pts.append((rx / ring_len, ry / ring_len, rz / ring_len))
    tip_idx = len(pts)
    pts.append((tx / ring_len, ty / ring_len, tz / ring_len))

    faces = []
    for i in range(num_rings - 1):
        row_a = i * ring_len
        row_b = (i + 1) * ring_len
        for k in range(ring_len):
            kn = (k + 1) % ring_len
            a = row_a + k
            b = row_a + kn
            c = row_b + kn
            d = row_b + k
            faces.append((a, b, c))
            faces.append((a, c, d))

    tip_ring_start = (num_rings - 1) * ring_len
    for k in range(ring_len):
        kn = (k + 1) % ring_len
        faces.append((root_idx, kn, k))
        faces.append((tip_idx, tip_ring_start + k, tip_ring_start + kn))

    faces = ensure_outward_winding(pts, faces)
    return pts, faces


def build_blade_mesh(cfg, preview_mode, clip_inner_to_hub_wall):
    jp = resolve_joint_params(cfg)
    if preview_mode:
        radial_steps = 12
        n_pts = 9
    else:
        radial_steps = int(cfg["blade"]["radial_sections"])
        if radial_steps < 10:
            radial_steps = 10
        n_pts = int(cfg["blade"]["profile_points"])
        if n_pts < 8:
            n_pts = 8

    if clip_inner_to_hub_wall and cfg["build"]["enable_reinforcement"]:
        r_start = jp["r_fillet_end"]
    elif clip_inner_to_hub_wall:
        r_start = jp["r_hub_out"] + 0.01
    else:
        r_start = jp["r_blade_start"]

    rings = []
    for i in range(radial_steps + 1):
        u = i / float(radial_steps)
        r_nom = r_start + u * (jp["r_tip"] - r_start)
        rings.append(compute_blade_base_ring(cfg, jp, r_nom, n_pts))

    return loft_rings_to_closed_mesh(rings)


def build_root_reinforcement_mesh(cfg, preview_mode, clip_inner_to_hub_wall):
    if not cfg["build"]["enable_reinforcement"]:
        return None

    jp = resolve_joint_params(cfg)
    if preview_mode:
        n_pts = 9
        n_out = 6
    else:
        n_pts = int(cfg["blade"]["profile_points"])
        if n_pts < 8:
            n_pts = 8
        n_out = int(cfg["root_strength"]["fillet_sections"])
        if n_out < 6:
            n_out = 6

    radii = []
    if clip_inner_to_hub_wall:
        radii.append(jp["r_hub_out"] + 0.01)
    else:
        radii.append(jp["r_fillet_start"])
        mid_r = jp["r_fillet_start"] + 0.55 * (jp["r_hub_out"] - jp["r_fillet_start"])
        radii.append(mid_r)
        radii.append(jp["r_hub_out"])

    for j in range(1, n_out + 1):
        s = j / float(n_out)
        radii.append(jp["r_hub_out"] + s * jp["fillet_len"])

    max_h_amp = jp["hub_height"] * 0.22
    if max_h_amp < 0.8:
        max_h_amp = 0.8
    fillet_amp = jp["fillet_len"] * 0.45
    if fillet_amp > max_h_amp:
        fillet_amp = max_h_amp

    rings = []
    for i in range(len(radii)):
        r_nom = radii[i]
        base_ring = compute_blade_base_ring(cfg, jp, r_nom, n_pts)
        normals = calc_ring_outward_normals_yz(base_ring)

        if r_nom <= jp["r_hub_out"]:
            f = 1.0
        else:
            denom = jp["fillet_len"]
            if denom < 0.000001:
                denom = 0.000001
            s = (r_nom - jp["r_hub_out"]) / denom
            f = fillet_flare_factor(s, cfg["root_strength"]["fillet_profile"])

        if clip_inner_to_hub_wall:
            inner_bias = 0.0
        else:
            inner_bias = -0.06

        offset_y_amp = fillet_amp * (0.45 * f + inner_bias)
        offset_z_amp = fillet_amp * (1.05 * f + inner_bias)

        fillet_ring = []
        for k in range(len(base_ring)):
            xr = base_ring[k][0]
            yr = base_ring[k][1]
            zr = base_ring[k][2]
            ny = normals[k][0]
            nz = normals[k][1]

            yf = yr + ny * offset_y_amp
            zf = zr + nz * offset_z_amp

            if f > 0.0 and abs(zf) > jp["z_fillet_hub_limit"]:
                if zf >= 0.0:
                    z_clamped = jp["z_fillet_hub_limit"]
                else:
                    z_clamped = -jp["z_fillet_hub_limit"]
                zf = zf * (1.0 - f) + z_clamped * f

            if r_nom <= jp["r_hub_out"]:
                y_max_safe = 0.85 * r_nom
                if abs(yf) > y_max_safe:
                    if yf >= 0.0:
                        yf = y_max_safe
                    else:
                        yf = -y_max_safe
                inside_r = r_nom * r_nom - yf * yf
                if inside_r < 0.25:
                    inside_r = 0.25
                xr = math.sqrt(inside_r)

            fillet_ring.append((xr, yf, zf))

        rings.append(fillet_ring)

    return loft_rings_to_closed_mesh(rings)


def build_hub_profile_2d(jp):
    r_in = jp["r_shaft_eff"]
    r_out = jp["r_hub_out"]
    z_top = jp["hub_height"] * 0.5
    z_bot = -z_top
    c_out = jp["hub_chamfer"]

    c_in = c_out * 0.5
    if c_in > 0.4:
        c_in = 0.4
    wall_quarter = (r_out - r_in) * 0.25
    if wall_quarter < 0.0:
        wall_quarter = 0.0
    if c_in > wall_quarter:
        c_in = wall_quarter

    prof = [
        (r_in + c_in, z_bot),
        (r_out - c_out, z_bot),
        (r_out, z_bot + c_out),
        (r_out, z_top - c_out),
        (r_out - c_out, z_top),
        (r_in + c_in, z_top),
        (r_in, z_top - c_in),
        (r_in, z_bot + c_in),
    ]
    return prof


def subdivide_hub_profile_for_mesh(prof):
    sub_pts = []
    is_inner = []
    n = len(prof)
    for idx in range(n):
        p0 = prof[idx]
        p1 = prof[(idx + 1) % n]
        if idx == 0 or idx == 2 or idx == 4 or idx == 6:
            steps = 3
        else:
            steps = 1

        for k in range(steps):
            t = k / float(steps)
            r_val = p0[0] + t * (p1[0] - p0[0])
            z_val = p0[1] + t * (p1[1] - p0[1])
            sub_pts.append((r_val, z_val))

            flag = False
            if idx == 6:
                flag = True
            elif (idx == 5 or idx == 7) and k == 0:
                flag = True
            is_inner.append(flag)

    return sub_pts, is_inner


def build_hub_mesh(cfg, preview_mode):
    jp = resolve_joint_params(cfg)
    if preview_mode:
        segs = 32
    else:
        segs = int(cfg["build"]["fn"])
        if segs < 20:
            segs = 20

    raw_prof = build_hub_profile_2d(jp)
    prof, inner_flags = subdivide_hub_profile_for_mesh(raw_prof)
    n_prof = len(prof)

    d_flat = cfg["hub"]["keyway_flat_mm"]
    if d_flat < 0.0:
        d_flat = 0.0
    max_flat = jp["r_shaft_eff"] * 0.9
    if d_flat > max_flat:
        d_flat = max_flat

    pts = []
    for s in range(segs):
        theta = s * 2.0 * math.pi / segs
        ct = math.cos(theta)
        st = math.sin(theta)
        for p_idx in range(n_prof):
            pr = prof[p_idx][0]
            pz = prof[p_idx][1]
            x = pr * ct
            y = pr * st
            if d_flat > 0.0 and inner_flags[p_idx] and x > (jp["r_shaft_eff"] - d_flat):
                x = jp["r_shaft_eff"] - d_flat
            pts.append((x, y, pz))

    faces = []
    for s in range(segs):
        sn = (s + 1) % segs
        base_a = s * n_prof
        base_b = sn * n_prof
        for k in range(n_prof):
            kn = (k + 1) % n_prof
            a = base_a + k
            b = base_b + k
            c = base_b + kn
            d = base_a + kn
            faces.append((a, b, c))
            faces.append((a, c, d))

    faces = ensure_outward_winding(pts, faces)
    return pts, faces


def loop_subdivide_mesh(vertices, faces, levels):
    verts = list(vertices)
    tris = list(faces)
    lvl_count = int(levels)
    if lvl_count < 0:
        lvl_count = 0

    for step in range(lvl_count):
        num_v = len(verts)
        vert_neighbors = []
        for i in range(num_v):
            vert_neighbors.append(set())

        edge_opposites = {}
        for i in range(len(tris)):
            a = tris[i][0]
            b = tris[i][1]
            c = tris[i][2]
            vert_neighbors[a].add(b)
            vert_neighbors[a].add(c)
            vert_neighbors[b].add(a)
            vert_neighbors[b].add(c)
            vert_neighbors[c].add(a)
            vert_neighbors[c].add(b)

            edges = ((a, b, c), (b, c, a), (c, a, b))
            for e_idx in range(3):
                u = edges[e_idx][0]
                v = edges[e_idx][1]
                opp = edges[e_idx][2]
                if u < v:
                    key = (u, v)
                else:
                    key = (v, u)
                if key not in edge_opposites:
                    edge_opposites[key] = []
                edge_opposites[key].append(opp)

        new_verts = []
        for i in range(num_v):
            new_verts.append(None)
        edge_mid_idx = {}

        for key in edge_opposites:
            u = key[0]
            v = key[1]
            opps = edge_opposites[key]
            vx0 = verts[u][0]
            vy0 = verts[u][1]
            vz0 = verts[u][2]
            vx1 = verts[v][0]
            vy1 = verts[v][1]
            vz1 = verts[v][2]
            if len(opps) == 2:
                ox0 = verts[opps[0]][0]
                oy0 = verts[opps[0]][1]
                oz0 = verts[opps[0]][2]
                ox1 = verts[opps[1]][0]
                oy1 = verts[opps[1]][1]
                oz1 = verts[opps[1]][2]
                pt = (
                    0.375 * (vx0 + vx1) + 0.125 * (ox0 + ox1),
                    0.375 * (vy0 + vy1) + 0.125 * (oy0 + oy1),
                    0.375 * (vz0 + vz1) + 0.125 * (oz0 + oz1),
                )
            else:
                pt = (0.5 * (vx0 + vx1), 0.5 * (vy0 + vy1), 0.5 * (vz0 + vz1))
            edge_mid_idx[key] = len(new_verts)
            new_verts.append(pt)

        for i in range(num_v):
            x = verts[i][0]
            y = verts[i][1]
            z = verts[i][2]
            nb = vert_neighbors[i]
            n = len(nb)
            if n == 0:
                new_verts[i] = (x, y, z)
            else:
                if n == 3:
                    beta = 3.0 / 16.0
                else:
                    beta = 3.0 / (8.0 * n)
                w_self = 1.0 - n * beta
                sx = 0.0
                sy = 0.0
                sz = 0.0
                for j in nb:
                    sx = sx + verts[j][0]
                    sy = sy + verts[j][1]
                    sz = sz + verts[j][2]
                new_verts[i] = (
                    w_self * x + beta * sx,
                    w_self * y + beta * sy,
                    w_self * z + beta * sz,
                )

        new_tris = []
        for i in range(len(tris)):
            a = tris[i][0]
            b = tris[i][1]
            c = tris[i][2]
            if a < b:
                ab = edge_mid_idx[(a, b)]
            else:
                ab = edge_mid_idx[(b, a)]
            if b < c:
                bc = edge_mid_idx[(b, c)]
            else:
                bc = edge_mid_idx[(c, b)]
            if c < a:
                ca = edge_mid_idx[(c, a)]
            else:
                ca = edge_mid_idx[(a, c)]

            new_tris.append((a, ab, ca))
            new_tris.append((b, bc, ab))
            new_tris.append((c, ca, bc))
            new_tris.append((ab, bc, ca))

        verts = new_verts
        tris = new_tris

    return verts, tris


def verify_mesh_watertight(faces):
    edge_counts = {}
    for i in range(len(faces)):
        a = faces[i][0]
        b = faces[i][1]
        c = faces[i][2]
        pairs = ((a, b), (b, c), (c, a))
        for p_idx in range(3):
            u = pairs[p_idx][0]
            v = pairs[p_idx][1]
            if u < v:
                key = (u, v)
            else:
                key = (v, u)
            if key not in edge_counts:
                edge_counts[key] = 0
            edge_counts[key] = edge_counts[key] + 1

    for key in edge_counts:
        if edge_counts[key] != 2:
            return False
    return True


def interp_point_y(p_in, p_out, y_cut):
    dy = p_out[1] - p_in[1]
    if abs(dy) > 0.000000001:
        t = (y_cut - p_in[1]) / dy
    else:
        t = 0.0
    nx = p_in[0] + t * (p_out[0] - p_in[0])
    nz = p_in[2] + t * (p_out[2] - p_in[2])
    return (nx, y_cut, nz)


def clip_triangles_halfspace_y(triangles, y_cut):
    clipped = []
    for i in range(len(triangles)):
        p1 = triangles[i][0]
        p2 = triangles[i][1]
        p3 = triangles[i][2]
        kind = triangles[i][3]
        pts = [p1, p2, p3]

        inside = []
        cnt = 0
        for k in range(3):
            if pts[k][1] >= y_cut:
                inside.append(True)
                cnt = cnt + 1
            else:
                inside.append(False)

        if cnt == 0:
            continue
        elif cnt == 3:
            clipped.append((p1, p2, p3, kind))
        elif cnt == 1:
            idx = 0
            for k in range(3):
                if inside[k]:
                    idx = k
                    break
            a = pts[idx]
            b = pts[(idx + 1) % 3]
            c = pts[(idx + 2) % 3]
            clipped.append((a, interp_point_y(a, b, y_cut), interp_point_y(a, c, y_cut), kind))
        else:
            idx = 0
            for k in range(3):
                if not inside[k]:
                    idx = k
                    break
            out_pt = pts[idx]
            in1 = pts[(idx + 1) % 3]
            in2 = pts[(idx + 2) % 3]
            q1 = interp_point_y(in1, out_pt, y_cut)
            q2 = interp_point_y(in2, out_pt, y_cut)
            clipped.append((in1, in2, q2, kind))
            clipped.append((in1, q2, q1, kind))

    return clipped


def compute_propeller_triangles(cfg, preview_mode):
    raw_smooth = int(cfg["build"]["smooth_level"])
    if raw_smooth < 0:
        raw_smooth = 0

    if preview_mode and raw_smooth > 1:
        smooth_level = 1
    else:
        smooth_level = raw_smooth

    if preview_mode and not cfg["build"]["cross_section_for_joint_check"]:
        clip_inner = True
    else:
        clip_inner = False

    blade_pts, blade_faces = build_blade_mesh(cfg, preview_mode, clip_inner)
    fillet_mesh = build_root_reinforcement_mesh(cfg, preview_mode, clip_inner)
    hub_pts, hub_faces = build_hub_mesh(cfg, preview_mode)

    if smooth_level > 0:
        blade_pts, blade_faces = loop_subdivide_mesh(blade_pts, blade_faces, smooth_level)
        if fillet_mesh is not None:
            f_pts, f_faces = loop_subdivide_mesh(fillet_mesh[0], fillet_mesh[1], smooth_level)
            fillet_mesh = (f_pts, f_faces)

    triangles = []
    for i in range(len(hub_faces)):
        i0 = hub_faces[i][0]
        i1 = hub_faces[i][1]
        i2 = hub_faces[i][2]
        triangles.append((hub_pts[i0], hub_pts[i1], hub_pts[i2], "hub"))

    total_blades = int(cfg["blade"]["num_blades"])
    if total_blades < 1:
        total_blades = 1

    if cfg["build"]["only_one_blade_for_test"]:
        blades_to_build = 1
    else:
        blades_to_build = total_blades

    for b_idx in range(blades_to_build):
        ang = b_idx * 2.0 * math.pi / total_blades
        ca = math.cos(ang)
        sa = math.sin(ang)

        rot_blade = []
        for p_idx in range(len(blade_pts)):
            px = blade_pts[p_idx][0]
            py = blade_pts[p_idx][1]
            pz = blade_pts[p_idx][2]
            rot_blade.append((px * ca - py * sa, px * sa + py * ca, pz))

        for f_idx in range(len(blade_faces)):
            i0 = blade_faces[f_idx][0]
            i1 = blade_faces[f_idx][1]
            i2 = blade_faces[f_idx][2]
            triangles.append((rot_blade[i0], rot_blade[i1], rot_blade[i2], "blade"))

        if fillet_mesh is not None:
            f_pts = fillet_mesh[0]
            f_faces = fillet_mesh[1]
            rot_fillet = []
            for p_idx in range(len(f_pts)):
                px = f_pts[p_idx][0]
                py = f_pts[p_idx][1]
                pz = f_pts[p_idx][2]
                rot_fillet.append((px * ca - py * sa, px * sa + py * ca, pz))

            for f_idx in range(len(f_faces)):
                i0 = f_faces[f_idx][0]
                i1 = f_faces[f_idx][1]
                i2 = f_faces[f_idx][2]
                triangles.append((rot_fillet[i0], rot_fillet[i1], rot_fillet[i2], "fillet"))

    if cfg["build"]["cross_section_for_joint_check"]:
        triangles = clip_triangles_halfspace_y(triangles, 0.0)

    return triangles


def write_binary_stl_fast(filepath, cfg):
    triangles = compute_propeller_triangles(cfg, False)
    header = b"PropSCAD Studio Reinforced UAV Propeller STL".ljust(80, b"\x00")
    f = open(filepath, "wb")
    f.write(header)
    f.write(struct.pack("<I", len(triangles)))

    for i in range(len(triangles)):
        p1 = triangles[i][0]
        p2 = triangles[i][1]
        p3 = triangles[i][2]

        ux = p2[0] - p1[0]
        uy = p2[1] - p1[1]
        uz = p2[2] - p1[2]

        vx = p3[0] - p1[0]
        vy = p3[1] - p1[1]
        vz = p3[2] - p1[2]

        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length == 0.0:
            length = 1.0

        packed = struct.pack(
            "<12fH",
            nx / length,
            ny / length,
            nz / length,
            p1[0],
            p1[1],
            p1[2],
            p2[0],
            p2[1],
            p2[2],
            p3[0],
            p3[1],
            p3[2],
            0,
        )
        f.write(packed)

    f.close()
    return len(triangles)


# =========================================================
# 4. ГЕНЕРАЦИЯ ЧИСТОГО КОДА OPENSCAD
# =========================================================

def format_pt_list(points):
    items = []
    for i in range(len(points)):
        p = points[i]
        items.append(f"[{p[0]:.4f}, {p[1]:.4f}, {p[2]:.4f}]")

    lines = []
    for i in range(0, len(items), 4):
        chunk = ", ".join(items[i:i + 4])
        lines.append("    " + chunk)
    return ",\n".join(lines)


def format_face_list(faces):
    items = []
    for i in range(len(faces)):
        fc = faces[i]
        items.append(f"[{fc[0]}, {fc[1]}, {fc[2]}]")

    lines = []
    for i in range(0, len(items), 6):
        chunk = ", ".join(items[i:i + 6])
        lines.append("    " + chunk)
    return ",\n".join(lines)


def generate_scad_code(cfg):
    jp = resolve_joint_params(cfg)
    blade_pts, blade_faces = build_blade_mesh(cfg, False, False)
    fillet_mesh = build_root_reinforcement_mesh(cfg, False, False)
    hub_prof = build_hub_profile_2d(jp)

    hub = cfg["hub"]
    blade = cfg["blade"]
    build = cfg["build"]

    total_blades = int(blade["num_blades"])
    if total_blades < 1:
        total_blades = 1

    if build["only_one_blade_for_test"]:
        blade_count_out = 1
    else:
        blade_count_out = total_blades

    angles = []
    for i in range(blade_count_out):
        ang = round(i * (360.0 / total_blades), 4)
        angles.append(f"{ang:.4f}")
    angles_str = ", ".join(angles)

    d_flat = hub["keyway_flat_mm"]
    if d_flat < 0.0:
        d_flat = 0.0
    if d_flat > jp["r_shaft_eff"] * 0.9:
        d_flat = jp["r_shaft_eff"] * 0.9

    blade_dia = blade["span_radius_mm"] * 2.0
    if blade_dia > jp["hub_height"]:
        cut_box = blade_dia + 20.0
    else:
        cut_box = jp["hub_height"] + 20.0

    hub_prof_items = []
    for i in range(len(hub_prof)):
        r_val = hub_prof[i][0]
        z_val = hub_prof[i][1]
        hub_prof_items.append(f"[{r_val:.4f}, {z_val:.4f}]")
    hub_prof_str = ",\n    ".join(hub_prof_items)

    if build["only_one_blade_for_test"]:
        flag_one = "true"
    else:
        flag_one = "false"

    if build["cross_section_for_joint_check"]:
        flag_cut = "true"
    else:
        flag_cut = "false"

    if build["enable_reinforcement"]:
        flag_reinf = "true"
    else:
        flag_reinf = "false"

    mount_dia = hub["mounting_holes_diameter_mm"] + build["shrinkage_tolerance_mm"]

    lines = [
        "// =============================================================================",
        "// PropSCAD Studio — Усиленный воздушный винт БПЛА (FDM-ready)",
        "// Все координаты профилей и галтелей предвычислены в Python.",
        "// =============================================================================",
        "",
        "// --- Точность сетки и допуски FDM ---",
        f"$fn = {int(build['fn'])};",
        f"shrinkage_tolerance_mm = {build['shrinkage_tolerance_mm']:.3f};",
        "",
        "// --- Параметры ступицы ---",
        f"hub_outer_radius_mm = {jp['r_hub_out']:.3f};",
        f"hub_shaft_radius_mm = {jp['r_shaft_eff']:.3f};",
        f"hub_height_mm       = {jp['hub_height']:.3f};",
        f"hub_chamfer_mm      = {jp['hub_chamfer']:.3f};",
        f"keyway_flat_mm      = {d_flat:.3f};",
        f"mount_holes_count   = {int(hub['mounting_holes_count'])};",
        f"mount_holes_pcd_mm  = {hub['mounting_holes_pcd_mm']:.3f};",
        f"mount_holes_dia_mm  = {mount_dia:.3f};",
        "",
        "// --- Параметры лопасти и усиления корня ---",
        f"blade_angles_deg       = [{angles_str}];",
        f"root_embed_depth_mm    = {jp['embed_depth']:.3f};",
        f"fillet_radius_mm       = {jp['fillet_len']:.3f};",
        f"transition_length_mm   = {jp['transition_len']:.3f};",
        "",
        "// --- Флаги отладки и печати ---",
        f"only_one_blade_for_test       = {flag_one};",
        f"cross_section_for_joint_check = {flag_cut};",
        f"enable_reinforcement          = {flag_reinf};",
        f"debug_cut_size_mm             = {cut_box:.2f};",
        "",
        "// =============================================================================",
        "// ПРЕДВЫЧИСЛЕННАЯ ГЕОМЕТРИЯ (ЧИСТЫЕ ЧИСЛА)",
        "// =============================================================================",
        "",
        "HUB_PROFILE_2D = [",
        f"    {hub_prof_str}",
        "];",
        "",
        "BLADE_POINTS = [",
        format_pt_list(blade_pts),
        "];",
        "",
        "BLADE_FACES = [",
        format_face_list(blade_faces),
        "];",
        "",
    ]

    if fillet_mesh is not None:
        lines.append("ROOT_FILLET_POINTS = [")
        lines.append(format_pt_list(fillet_mesh[0]))
        lines.append("];")
        lines.append("")
        lines.append("ROOT_FILLET_FACES = [")
        lines.append(format_face_list(fillet_mesh[1]))
        lines.append("];")
        lines.append("")
    else:
        lines.append("ROOT_FILLET_POINTS = [];")
        lines.append("ROOT_FILLET_FACES  = [];")
        lines.append("")

    module_lines = [
        "// =============================================================================",
        "// МОДУЛИ КОНСТРУКЦИИ",
        "// =============================================================================",
        "",
        "// Ступица: тело вращения с фасками, лыской под D-вал и крепежными отверстиями",
        "module hub() {",
        "    difference() {",
        "        rotate_extrude(convexity = 4)",
        "            polygon(points = HUB_PROFILE_2D);",
        "",
        "        if (mount_holes_count > 0) {",
        "            for (k = [0 : mount_holes_count - 1]) {",
        "                rotate([0, 0, k * (360 / mount_holes_count)])",
        "                    translate([mount_holes_pcd_mm / 2, 0, 0])",
        "                        cylinder(h = hub_height_mm + 2, d = mount_holes_dia_mm, center = true);",
        "            }",
        "        }",
        "    }",
        "",
        "    if (keyway_flat_mm > 0) {",
        "        shaft_d = hub_shaft_radius_mm * 2;",
        "        intersection() {",
        "            cylinder(h = hub_height_mm, d = shaft_d, center = true);",
        "            translate([shaft_d - keyway_flat_mm, 0, 0])",
        "                cube([shaft_d, shaft_d + 1, hub_height_mm], center = true);",
        "        }",
        "    }",
        "}",
        "",
        "// Тело одной лопасти с глубоким цилиндрическим хвостовиком и переходным утолщением",
        "module blade_body() {",
        "    polyhedron(points = BLADE_POINTS, faces = BLADE_FACES, convexity = 6);",
        "}",
        "",
        "// Плавная корневая галтель вокруг основания лопасти",
        "module root_reinforcement() {",
        "    if (enable_reinforcement && len(ROOT_FILLET_POINTS) > 0) {",
        "        polyhedron(points = ROOT_FILLET_POINTS, faces = ROOT_FILLET_FACES, convexity = 6);",
        "    }",
        "}",
        "",
        "// Полная сборка пропеллера с поддержкой тестовых и отладочных режимов",
        "module assembly() {",
        "    module _propeller_solid() {",
        "        union() {",
        "            hub();",
        "            for (angle = blade_angles_deg) {",
        "                rotate([0, 0, angle]) {",
        "                    blade_body();",
        "                    root_reinforcement();",
        "                }",
        "            }",
        "        }",
        "    }",
        "",
        "    if (cross_section_for_joint_check) {",
        "        difference() {",
        "            _propeller_solid();",
        "            translate([0, -debug_cut_size_mm / 2, 0])",
        "                cube([debug_cut_size_mm, debug_cut_size_mm, debug_cut_size_mm], center = true);",
        "        }",
        "    } else {",
        "        _propeller_solid();",
        "    }",
        "}",
        "",
        "assembly();",
        "",
    ]

    for i in range(len(module_lines)):
        lines.append(module_lines[i])

    return "\n".join(lines)


# =========================================================
# 5. ГРАФИЧЕСКИЙ ИНТЕРФЕЙС (TKINTER)
# =========================================================

FILLET_LABELS_TO_KEYS = {
    "Вогнутая дуга (макс. прочность)": "concave_arc",
    "Плавная S-образная": "cubic_flare",
    "Конический скос": "linear_bevel",
}
FILLET_KEYS_TO_LABELS = {
    "concave_arc": "Вогнутая дуга (макс. прочность)",
    "cubic_flare": "Плавная S-образная",
    "linear_bevel": "Конический скос",
}


def sort_by_depth(item):
    return item[0]


def find_openscad_executable():
    candidates = [
        shutil.which("openscad"),
        r"C:\Program Files\OpenSCAD\openscad.exe",
        r"C:\Program Files (x86)\OpenSCAD\openscad.exe",
        "/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
        "/usr/bin/openscad",
    ]
    for i in range(len(candidates)):
        path = candidates[i]
        if path and os.path.isfile(path):
            return path
    return None


class PropellerStudioApp(tk.Tk):
    def __init__(self, initial_cfg):
        super().__init__()
        self.title("PropSCAD Studio — Генератор прочных винтов БПЛА")
        self.geometry("1260x800")
        self.minsize(1040, 680)
        self.configure(bg="#ffffff")

        self.presets_file = os.path.join(get_base_dir(), "presets.json")
        self.presets = create_default_presets()
        self.load_presets_from_disk(True)

        self.vars = {}
        self.wireframe_var = tk.BooleanVar(value=False)
        found_exe = find_openscad_executable()
        if found_exe is None:
            found_exe = ""
        self.openscad_path_var = tk.StringVar(value=found_exe)

        self.rot_yaw = -0.65
        self.rot_pitch = 0.58
        self.zoom = 1.90
        self.last_mouse = (0, 0)

        self.export_message_title = ""
        self.export_message_text = ""
        self.export_is_error = False
        self.preset_dialog = None
        self.new_preset_name_var = None

        self.setup_styles()
        self.init_variables(initial_cfg)
        self.build_ui()
        self.redraw_preview()

    def setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background="#ffffff")
        style.configure("Card.TFrame", background="#f8fafc")
        style.configure("TLabelframe", background="#f8fafc", foreground="#0f172a")
        style.configure("TLabelframe.Label", background="#f8fafc", foreground="#0369a1", font=("Segoe UI", 9, "bold"))
        style.configure("TLabel", background="#f8fafc", foreground="#0f172a", font=("Segoe UI", 9))
        style.configure("Hint.TLabel", background="#f8fafc", foreground="#475569", font=("Segoe UI", 8))
        style.configure("Header.TLabel", background="#ffffff", foreground="#0f172a", font=("Segoe UI", 13, "bold"))
        style.configure("Accent.TButton", background="#0284c7", foreground="#ffffff", font=("Segoe UI", 10, "bold"), padding=8)
        style.map("Accent.TButton", background=[("active", "#0369a1")])
        style.configure("Secondary.TButton", background="#e2e8f0", foreground="#0f172a", font=("Segoe UI", 9), padding=6)
        style.map("Secondary.TButton", background=[("active", "#cbd5e1")])

    def init_variables(self, cfg):
        hub = cfg["hub"]
        blade = cfg["blade"]
        rs = cfg["root_strength"]
        build = cfg["build"]

        self.vars["hub_diameter_mm"] = tk.DoubleVar(value=hub["outer_radius_mm"] * 2.0)
        self.vars["shaft_diameter_mm"] = tk.DoubleVar(value=hub["inner_radius_mm"] * 2.0)
        self.vars["hub_height_mm"] = tk.DoubleVar(value=hub["height_mm"])
        self.vars["hub_chamfer_mm"] = tk.DoubleVar(value=hub["chamfer_mm"])
        self.vars["hub_keyway_flat_mm"] = tk.DoubleVar(value=hub["keyway_flat_mm"])
        self.vars["hub_mount_count"] = tk.IntVar(value=hub["mounting_holes_count"])
        self.vars["hub_mount_pcd_mm"] = tk.DoubleVar(value=hub["mounting_holes_pcd_mm"])
        self.vars["hub_mount_dia_mm"] = tk.DoubleVar(value=hub["mounting_holes_diameter_mm"])

        self.vars["num_blades"] = tk.IntVar(value=blade["num_blades"])
        self.vars["diameter_mm"] = tk.DoubleVar(value=blade["span_radius_mm"] * 2.0)
        self.vars["pitch_mm"] = tk.DoubleVar(value=blade["pitch_mm"])
        self.vars["root_chord_mm"] = tk.DoubleVar(value=blade["root_chord_mm"])
        self.vars["tip_chord_mm"] = tk.DoubleVar(value=blade["tip_chord_mm"])
        self.vars["base_thickness_pct"] = tk.DoubleVar(value=blade["base_thickness_pct"])
        self.vars["sweep_deg"] = tk.DoubleVar(value=blade["sweep_deg"])
        self.vars["rake_deg"] = tk.DoubleVar(value=blade["rake_deg"])
        self.vars["direction"] = tk.StringVar(value=blade["direction"])

        self.vars["enable_reinforcement"] = tk.BooleanVar(value=build["enable_reinforcement"])
        self.vars["root_embed_depth_mm"] = tk.DoubleVar(value=rs["root_embed_depth_mm"])
        self.vars["fillet_radius_mm"] = tk.DoubleVar(value=rs["fillet_radius_mm"])
        self.vars["root_thickness_multiplier"] = tk.DoubleVar(value=rs["root_thickness_multiplier"])
        self.vars["transition_length_mm"] = tk.DoubleVar(value=rs["transition_length_mm"])

        fillet_key = rs["fillet_profile"]
        if fillet_key in FILLET_KEYS_TO_LABELS:
            fillet_lbl = FILLET_KEYS_TO_LABELS[fillet_key]
        else:
            fillet_lbl = "Вогнутая дуга (макс. прочность)"
        self.vars["fillet_label"] = tk.StringVar(value=fillet_lbl)

        self.vars["fn"] = tk.IntVar(value=build["fn"])
        self.vars["radial_sections"] = tk.IntVar(value=blade["radial_sections"])
        self.vars["profile_points"] = tk.IntVar(value=blade["profile_points"])
        self.vars["shrinkage_tolerance_mm"] = tk.DoubleVar(value=build["shrinkage_tolerance_mm"])
        self.vars["min_printable_thickness_mm"] = tk.DoubleVar(value=build["min_printable_thickness_mm"])
        self.vars["only_one_blade_for_test"] = tk.BooleanVar(value=build["only_one_blade_for_test"])
        self.vars["cross_section_for_joint_check"] = tk.BooleanVar(value=build["cross_section_for_joint_check"])

    def apply_config_to_vars(self, cfg):
        hub = cfg["hub"]
        blade = cfg["blade"]
        rs = cfg["root_strength"]
        build = cfg["build"]

        fillet_key = rs["fillet_profile"]
        if fillet_key in FILLET_KEYS_TO_LABELS:
            fillet_lbl = FILLET_KEYS_TO_LABELS[fillet_key]
        else:
            fillet_lbl = "Вогнутая дуга (макс. прочность)"

        mapping = {
            "hub_diameter_mm": hub["outer_radius_mm"] * 2.0,
            "shaft_diameter_mm": hub["inner_radius_mm"] * 2.0,
            "hub_height_mm": hub["height_mm"],
            "hub_chamfer_mm": hub["chamfer_mm"],
            "hub_keyway_flat_mm": hub["keyway_flat_mm"],
            "hub_mount_count": hub["mounting_holes_count"],
            "hub_mount_pcd_mm": hub["mounting_holes_pcd_mm"],
            "hub_mount_dia_mm": hub["mounting_holes_diameter_mm"],
            "num_blades": blade["num_blades"],
            "diameter_mm": blade["span_radius_mm"] * 2.0,
            "pitch_mm": blade["pitch_mm"],
            "root_chord_mm": blade["root_chord_mm"],
            "tip_chord_mm": blade["tip_chord_mm"],
            "base_thickness_pct": blade["base_thickness_pct"],
            "sweep_deg": blade["sweep_deg"],
            "rake_deg": blade["rake_deg"],
            "direction": blade["direction"],
            "enable_reinforcement": build["enable_reinforcement"],
            "root_embed_depth_mm": rs["root_embed_depth_mm"],
            "fillet_radius_mm": rs["fillet_radius_mm"],
            "root_thickness_multiplier": rs["root_thickness_multiplier"],
            "transition_length_mm": rs["transition_length_mm"],
            "fillet_label": fillet_lbl,
            "fn": build["fn"],
            "radial_sections": blade["radial_sections"],
            "profile_points": blade["profile_points"],
            "shrinkage_tolerance_mm": build["shrinkage_tolerance_mm"],
            "min_printable_thickness_mm": build["min_printable_thickness_mm"],
            "only_one_blade_for_test": build["only_one_blade_for_test"],
            "cross_section_for_joint_check": build["cross_section_for_joint_check"],
        }
        for key in mapping:
            if key in self.vars:
                self.vars[key].set(mapping[key])

    def get_current_config(self):
        v = self.vars
        cfg = make_default_config()

        cfg["hub"]["outer_radius_mm"] = float(v["hub_diameter_mm"].get()) / 2.0
        cfg["hub"]["inner_radius_mm"] = float(v["shaft_diameter_mm"].get()) / 2.0
        cfg["hub"]["height_mm"] = float(v["hub_height_mm"].get())
        cfg["hub"]["chamfer_mm"] = float(v["hub_chamfer_mm"].get())
        cfg["hub"]["keyway_flat_mm"] = float(v["hub_keyway_flat_mm"].get())
        cfg["hub"]["mounting_holes_count"] = int(v["hub_mount_count"].get())
        cfg["hub"]["mounting_holes_pcd_mm"] = float(v["hub_mount_pcd_mm"].get())
        cfg["hub"]["mounting_holes_diameter_mm"] = float(v["hub_mount_dia_mm"].get())

        cfg["blade"]["num_blades"] = int(v["num_blades"].get())
        cfg["blade"]["span_radius_mm"] = float(v["diameter_mm"].get()) / 2.0
        cfg["blade"]["radial_sections"] = int(v["radial_sections"].get())
        cfg["blade"]["profile_points"] = int(v["profile_points"].get())
        cfg["blade"]["pitch_mm"] = float(v["pitch_mm"].get())
        cfg["blade"]["root_chord_mm"] = float(v["root_chord_mm"].get())
        cfg["blade"]["tip_chord_mm"] = float(v["tip_chord_mm"].get())
        cfg["blade"]["base_thickness_pct"] = float(v["base_thickness_pct"].get())
        cfg["blade"]["sweep_deg"] = float(v["sweep_deg"].get())
        cfg["blade"]["rake_deg"] = float(v["rake_deg"].get())
        cfg["blade"]["direction"] = str(v["direction"].get())

        fillet_lbl = str(v["fillet_label"].get())
        if fillet_lbl in FILLET_LABELS_TO_KEYS:
            fillet_key = FILLET_LABELS_TO_KEYS[fillet_lbl]
        else:
            fillet_key = "concave_arc"

        cfg["root_strength"]["root_embed_depth_mm"] = float(v["root_embed_depth_mm"].get())
        cfg["root_strength"]["transition_length_mm"] = float(v["transition_length_mm"].get())
        cfg["root_strength"]["fillet_radius_mm"] = float(v["fillet_radius_mm"].get())
        cfg["root_strength"]["fillet_profile"] = fillet_key
        cfg["root_strength"]["root_thickness_multiplier"] = float(v["root_thickness_multiplier"].get())

        cfg["build"]["fn"] = int(v["fn"].get())
        cfg["build"]["shrinkage_tolerance_mm"] = float(v["shrinkage_tolerance_mm"].get())
        cfg["build"]["min_printable_thickness_mm"] = float(v["min_printable_thickness_mm"].get())
        cfg["build"]["only_one_blade_for_test"] = bool(v["only_one_blade_for_test"].get())
        cfg["build"]["cross_section_for_joint_check"] = bool(v["cross_section_for_joint_check"].get())
        cfg["build"]["enable_reinforcement"] = bool(v["enable_reinforcement"].get())

        return cfg

    def build_ui(self):
        top = ttk.Frame(self, padding=(14, 10))
        top.pack(fill=tk.X)
        ttk.Label(top, text="PropSCAD Studio", style="Header.TLabel").pack(side=tk.LEFT)

        preset_bar = ttk.Frame(top)
        preset_bar.pack(side=tk.RIGHT)
        ttk.Label(preset_bar, text="Готовый пресет:", background="#ffffff").pack(side=tk.LEFT, padx=(0, 6))
        preset_names = list(self.presets.keys())
        self.preset_combo = ttk.Combobox(preset_bar, values=preset_names, state="readonly", width=36)
        if len(preset_names) > 0:
            self.preset_combo.current(0)
        self.preset_combo.pack(side=tk.LEFT, padx=4)
        self.preset_combo.bind("<<ComboboxSelected>>", self.on_select_preset)

        ttk.Button(preset_bar, text="Загрузить JSON", style="Secondary.TButton", command=self.import_presets_json).pack(side=tk.LEFT, padx=3)
        ttk.Button(preset_bar, text="Сохранить JSON", style="Secondary.TButton", command=self.save_current_preset).pack(side=tk.LEFT, padx=3)

        main = ttk.Frame(self, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        left_panel = ttk.Frame(main, style="Card.TFrame", padding=10, width=420)
        left_panel.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 12))
        left_panel.pack_propagate(False)

        notebook = ttk.Notebook(left_panel)
        notebook.pack(fill=tk.BOTH, expand=True)

        tab_blades = ttk.Frame(notebook, style="Card.TFrame", padding=8)
        tab_hub = ttk.Frame(notebook, style="Card.TFrame", padding=8)
        tab_strength = ttk.Frame(notebook, style="Card.TFrame", padding=8)

        notebook.add(tab_blades, text="1. Лопасти")
        notebook.add(tab_hub, text="2. Ступица и вал")
        notebook.add(tab_strength, text="3. Усиление и FDM")

        grp_size = ttk.LabelFrame(tab_blades, text="Основные размеры винта", padding=6)
        grp_size.pack(fill=tk.X, pady=(0, 6))
        self.add_slider(grp_size, "num_blades", "Количество лопастей, шт", 2, 12, 1)
        self.add_slider(grp_size, "diameter_mm", "Диаметр винта, мм", 30, 400, 1)
        self.add_slider(grp_size, "pitch_mm", "Шаг винта, мм", 15, 350, 1)

        grp_shape = ttk.LabelFrame(tab_blades, text="Форма крыла", padding=6)
        grp_shape.pack(fill=tk.X, pady=(0, 6))
        self.add_slider(grp_shape, "root_chord_mm", "Ширина у корня, мм", 5, 60, 0.5)
        self.add_slider(grp_shape, "tip_chord_mm", "Ширина на конце, мм", 2, 45, 0.5)
        self.add_slider(grp_shape, "base_thickness_pct", "Толщина профиля, %", 6, 24, 0.5)
        self.add_slider(grp_shape, "sweep_deg", "Стреловидность (изгиб), град", -15, 35, 1)
        self.add_slider(grp_shape, "rake_deg", "Угол наклона, град", -10, 20, 1)

        dir_frame = ttk.Frame(tab_blades, style="Card.TFrame")
        dir_frame.pack(fill=tk.X, pady=4)
        ttk.Label(dir_frame, text="Направление вращения:").pack(side=tk.LEFT)
        ttk.Radiobutton(dir_frame, text="CCW", variable=self.vars["direction"], value="CCW", command=self.redraw_preview).pack(side=tk.RIGHT, padx=6)
        ttk.Radiobutton(dir_frame, text="CW", variable=self.vars["direction"], value="CW", command=self.redraw_preview).pack(side=tk.RIGHT, padx=6)

        grp_hub = ttk.LabelFrame(tab_hub, text="Габариты и фаски ступицы", padding=6)
        grp_hub.pack(fill=tk.X, pady=(0, 6))
        self.add_slider(grp_hub, "hub_diameter_mm", "Диаметр ступицы, мм", 8, 60, 0.5)
        self.add_slider(grp_hub, "hub_height_mm", "Высота ступицы, мм", 4, 35, 0.5)
        self.add_slider(grp_hub, "hub_chamfer_mm", "Фаска краёв (сглаживание), мм", 0.0, 2.5, 0.1)

        grp_shaft = ttk.LabelFrame(tab_hub, text="Посадка на вал двигателя", padding=6)
        grp_shaft.pack(fill=tk.X, pady=(0, 6))
        self.add_slider(grp_shaft, "shaft_diameter_mm", "Диаметр вала, мм", 1.5, 25, 0.25)
        self.add_slider(grp_shaft, "hub_keyway_flat_mm", "Срез под D-вал (0 = круглый), мм", 0.0, 4.0, 0.1)
        self.add_slider(grp_shaft, "shrinkage_tolerance_mm", "Зазор на усадку пластика, мм", 0.0, 0.5, 0.05)

        self.hub_health_label = ttk.Label(tab_hub, text="", style="Hint.TLabel")
        self.hub_health_label.pack(anchor=tk.W, pady=4)

        grp_root = ttk.LabelFrame(tab_strength, text="Защита от отрыва лопасти", padding=6)
        grp_root.pack(fill=tk.X, pady=(0, 6))
        ttk.Checkbutton(
            grp_root,
            text="Включить усиление корня и плавную галтель",
            variable=self.vars["enable_reinforcement"],
            command=self.redraw_preview,
        ).pack(anchor=tk.W, pady=(0, 4))
        self.add_slider(grp_root, "root_embed_depth_mm", "Глубина захода в ступицу, мм", 0.8, 10.0, 0.2)
        self.add_slider(grp_root, "fillet_radius_mm", "Размер плавной галтели, мм", 1.0, 10.0, 0.2)
        self.add_slider(grp_root, "root_thickness_multiplier", "Утолщение основания, ×", 1.0, 2.5, 0.05)
        self.add_slider(grp_root, "transition_length_mm", "Длина плавного перехода, мм", 4.0, 35.0, 0.5)

        fillet_row = ttk.Frame(grp_root, style="Card.TFrame")
        fillet_row.pack(fill=tk.X, pady=3)
        ttk.Label(fillet_row, text="Форма галтели:").pack(side=tk.LEFT)
        fil_cb = ttk.Combobox(
            fillet_row,
            textvariable=self.vars["fillet_label"],
            values=list(FILLET_LABELS_TO_KEYS.keys()),
            state="readonly",
            width=26,
        )
        fil_cb.pack(side=tk.RIGHT)
        fil_cb.bind("<<ComboboxSelected>>", self.on_event_redraw)

        grp_fdm = ttk.LabelFrame(tab_strength, text="Печать FDM и режимы проверки", padding=6)
        grp_fdm.pack(fill=tk.X, pady=(0, 4))

        q_row = ttk.Frame(grp_fdm, style="Card.TFrame")
        q_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(q_row, text="Быстро", style="Secondary.TButton", command=self.set_quality_fast).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        ttk.Button(q_row, text="Стандарт", style="Secondary.TButton", command=self.set_quality_medium).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        ttk.Button(q_row, text="Высоко", style="Secondary.TButton", command=self.set_quality_high).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)

        self.add_slider(grp_fdm, "fn", "Гладкость ступицы ($fn)", 24, 96, 4)
        self.add_slider(grp_fdm, "min_printable_thickness_mm", "Мин. толщина печати (2 прохода), мм", 0.0, 1.4, 0.1)

        ttk.Checkbutton(
            grp_fdm,
            text="Тест-печать: только 1 лопасть (проверка стыка)",
            variable=self.vars["only_one_blade_for_test"],
            command=self.redraw_preview,
        ).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(
            grp_fdm,
            text="Показать разрез ступицы и корня лопасти",
            variable=self.vars["cross_section_for_joint_check"],
            command=self.redraw_preview,
        ).pack(anchor=tk.W, pady=2)

        actions = ttk.Frame(left_panel, style="Card.TFrame")
        actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(actions, text="Экспорт STL для 3D-принтера", style="Accent.TButton", command=self.export_stl_action).pack(fill=tk.X, pady=3)

        btn_row = ttk.Frame(actions, style="Card.TFrame")
        btn_row.pack(fill=tk.X)
        ttk.Button(btn_row, text="Открыть в OpenSCAD", style="Secondary.TButton", command=self.open_in_openscad).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 3))
        ttk.Button(btn_row, text="Сохранить .scad", style="Secondary.TButton", command=self.save_scad_file).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(3, 0))

        right_panel = ttk.Frame(main, style="Card.TFrame", padding=10)
        right_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(right_panel, style="Card.TFrame")
        toolbar.pack(fill=tk.X, pady=(0, 6))
        self.stats_label = ttk.Label(toolbar, text="3D Предпросмотр")
        self.stats_label.pack(side=tk.LEFT)

        ttk.Checkbutton(toolbar, text="Сетка", variable=self.wireframe_var, command=self.redraw_preview).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(toolbar, text="Сброс вида", style="Secondary.TButton", command=self.reset_camera).pack(side=tk.RIGHT, padx=4)

        self.canvas = tk.Canvas(right_panel, bg="#ffffff", highlightthickness=1, highlightbackground="#cbd5e1")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<ButtonPress-1>", self.on_mouse_down)
        self.canvas.bind("<B1-Motion>", self.on_mouse_drag)
        self.canvas.bind("<ButtonPress-3>", self.on_right_click)
        self.canvas.bind("<MouseWheel>", self.on_mouse_wheel)
        self.canvas.bind("<Configure>", self.on_event_redraw)

        footer = ttk.Frame(right_panel, style="Card.TFrame")
        footer.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(
            footer,
            text="Ступица (серый) · Усиление и галтель (бирюзовый) · Лопасть (синий)   |   ЛКМ: поворот · Колесо: зум · ПКМ: сброс",
            style="Hint.TLabel",
        ).pack(side=tk.LEFT)

    def add_slider(self, parent, key, label_text, min_v, max_v, step):
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill=tk.X, pady=1)
        ttk.Label(row, text=label_text).pack(side=tk.LEFT)
        spn = ttk.Spinbox(
            row,
            from_=min_v,
            to=max_v,
            increment=step,
            textvariable=self.vars[key],
            width=7,
            command=self.redraw_preview,
        )
        spn.pack(side=tk.RIGHT)
        spn.bind("<Return>", self.on_event_redraw)
        scale = ttk.Scale(
            parent,
            from_=min_v,
            to=max_v,
            variable=self.vars[key],
            command=self.on_scale_change,
        )
        scale.pack(fill=tk.X, pady=(0, 2))

    def on_scale_change(self, _value):
        self.redraw_preview()

    def on_event_redraw(self, _event):
        self.redraw_preview()

    def on_right_click(self, _event):
        self.reset_camera()

    def set_quality_fast(self):
        self.apply_quality(32, 14, 10)

    def set_quality_medium(self):
        self.apply_quality(48, 22, 14)

    def set_quality_high(self):
        self.apply_quality(72, 30, 20)

    def apply_quality(self, fn_val, radial_val, profile_val):
        self.vars["fn"].set(fn_val)
        self.vars["radial_sections"].set(radial_val)
        self.vars["profile_points"].set(profile_val)
        self.redraw_preview()

    def reset_camera(self):
        self.rot_yaw = -0.65
        self.rot_pitch = 0.58
        self.zoom = 1.90
        self.redraw_preview()

    def on_mouse_down(self, event):
        self.last_mouse = (event.x, event.y)

    def on_mouse_drag(self, event):
        dx = event.x - self.last_mouse[0]
        dy = event.y - self.last_mouse[1]
        self.last_mouse = (event.x, event.y)
        self.rot_yaw = self.rot_yaw + dx * 0.01
        self.rot_pitch = clamp_val(self.rot_pitch + dy * 0.01, -1.4, 1.4)
        self.redraw_preview()

    def on_mouse_wheel(self, event):
        if event.delta > 0:
            factor = 1.1
        else:
            factor = 0.9
        self.zoom = clamp_val(self.zoom * factor, 0.5, 6.0)
        self.redraw_preview()

    def redraw_preview(self):
        self.canvas.delete("all")
        cfg = self.get_current_config()
        jp = resolve_joint_params(cfg)
        blade = cfg["blade"]
        build = cfg["build"]

        wall = jp["r_hub_out"] - jp["r_shaft_eff"]
        if wall < 1.8:
            self.hub_health_label.config(text=f"Стенка ступицы: {wall:.1f} мм (тонкая — увеличьте Ø ступицы!)")
        else:
            self.hub_health_label.config(text=f"Толщина стенки: {wall:.1f} мм · Заход корня: {jp['embed_depth']:.1f} мм")

        w = self.canvas.winfo_width()
        if w < 300:
            w = 300
        h = self.canvas.winfo_height()
        if h < 300:
            h = 300
        cx = w / 2.0
        cy = h / 2.0

        min_wh = w
        if h < min_wh:
            min_wh = h
        blade_dia = blade["span_radius_mm"] * 2.0
        denom = blade_dia * 1.15
        if denom < 40.0:
            denom = 40.0
        scale = (min_wh / denom) * self.zoom

        triangles = compute_propeller_triangles(cfg, True)
        cyaw = math.cos(self.rot_yaw)
        syaw = math.sin(self.rot_yaw)
        cpit = math.cos(self.rot_pitch)
        spit = math.sin(self.rot_pitch)

        wire = self.wireframe_var.get()
        if not build["cross_section_for_joint_check"] and not wire:
            cull_backfaces = True
        else:
            cull_backfaces = False

        # Направление света для красивой объемной отрисовки
        lx = -0.35
        ly = 0.45
        lz = 0.82

        projected = []
        for i in range(len(triangles)):
            p1 = triangles[i][0]
            p2 = triangles[i][1]
            p3 = triangles[i][2]
            kind = triangles[i][3]

            # Поворачиваем все три вершины в координаты камеры
            x1_a = p1[0] * cyaw - p1[1] * syaw
            y1_a = p1[0] * syaw + p1[1] * cyaw
            c1x = x1_a
            c1y = y1_a * cpit - p1[2] * spit
            c1z = y1_a * spit + p1[2] * cpit

            x2_a = p2[0] * cyaw - p2[1] * syaw
            y2_a = p2[0] * syaw + p2[1] * cyaw
            c2x = x2_a
            c2y = y2_a * cpit - p2[2] * spit
            c2z = y2_a * spit + p2[2] * cpit

            x3_a = p3[0] * cyaw - p3[1] * syaw
            y3_a = p3[0] * syaw + p3[1] * cyaw
            c3x = x3_a
            c3y = y3_a * cpit - p3[2] * spit
            c3z = y3_a * spit + p3[2] * cpit

            ux = c2x - c1x
            uy = c2y - c1y
            uz = c2z - c1z
            vx = c3x - c1x
            vy = c3y - c1y
            vz = c3z - c1z

            nx = uy * vz - uz * vy
            ny = uz * vx - ux * vz
            nz = ux * vy - uy * vx

            if cull_backfaces and nz <= 0.0:
                continue

            norm_len = math.sqrt(nx * nx + ny * ny + nz * nz)
            if norm_len < 0.000000001:
                continue

            nx_u = nx / norm_len
            ny_u = ny / norm_len
            nz_u = nz / norm_len
            if nz_u < 0.0:
                nx_u = -nx_u
                ny_u = -ny_u
                nz_u = -nz_u

            dot_l = nx_u * lx + ny_u * ly + nz_u * lz
            if dot_l < 0.0:
                dot_l = 0.0
            shade = 0.36 + 0.64 * dot_l
            if shade > 1.0:
                shade = 1.0

            avg_z = (c1z + c2z + c3z) / 3.0
            s1x = cx + c1x * scale
            s1y = cy - c1y * scale
            s2x = cx + c2x * scale
            s2y = cy - c2y * scale
            s3x = cx + c3x * scale
            s3y = cy - c3y * scale

            projected.append((avg_z, shade, s1x, s1y, s2x, s2y, s3x, s3y, kind))

        projected.sort(key=sort_by_depth)

        for i in range(len(projected)):
            item = projected[i]
            shade = item[1]
            s1x = item[2]
            s1y = item[3]
            s2x = item[4]
            s2y = item[5]
            s3x = item[6]
            s3y = item[7]
            kind = item[8]

            if kind == "hub":
                r = int(105 * shade)
                g = int(118 * shade)
                b = int(138 * shade)
            elif kind == "fillet":
                r = int(16 * shade)
                g = int(163 * shade)
                b = int(148 * shade)
            else:
                r = int(14 * shade)
                g = int(132 * shade)
                b = int(206 * shade)

            if wire:
                fill_col = ""
                outline_col = "#0284c7"
            else:
                fill_col = f"#{r:02x}{g:02x}{b:02x}"
                outline_col = fill_col

            self.canvas.create_polygon(s1x, s1y, s2x, s2y, s3x, s3y, fill=fill_col, outline=outline_col)

        inches = blade_dia / 25.4
        self.stats_label.config(
            text=f"Ø{blade_dia:.0f} мм ({inches:.1f}\") × шаг {blade['pitch_mm']:.0f} мм · "
            f"Лопастей: {blade['num_blades']} · Стык: заход {jp['embed_depth']:.1f} мм / галтель {jp['fillet_len']:.1f} мм"
        )

    def save_scad_file(self):
        cfg = self.get_current_config()
        dia = int(cfg["blade"]["span_radius_mm"] * 2.0)
        pitch = int(cfg["blade"]["pitch_mm"])
        blades = int(cfg["blade"]["num_blades"])
        filepath = filedialog.asksaveasfilename(
            title="Сохранить .scad",
            defaultextension=".scad",
            filetypes=[("OpenSCAD files", "*.scad"), ("All files", "*.*")],
            initialfile=f"propeller_{dia}x{pitch}_{blades}B.scad",
        )
        if not filepath:
            return
        f = open(filepath, "w", encoding="utf-8")
        f.write(generate_scad_code(cfg))
        f.close()
        messagebox.showinfo("Сохранено", f"Файл .scad сохранен:\n{filepath}")

    def open_in_openscad(self):
        exe = self.openscad_path_var.get()
        if not exe:
            exe = find_openscad_executable()
        if not exe or not os.path.isfile(exe):
            exe = filedialog.askopenfilename(
                title="Укажите путь к openscad.exe",
                filetypes=[("OpenSCAD Executable", "openscad*"), ("All files", "*.*")],
            )
            if not exe:
                return
            self.openscad_path_var.set(exe)

        temp_scad = os.path.join(tempfile.gettempdir(), "propscad_reinforced_preview.scad")
        f = open(temp_scad, "w", encoding="utf-8")
        f.write(generate_scad_code(self.get_current_config()))
        f.close()
        subprocess.Popen([exe, temp_scad])

    def show_export_result(self):
        if self.export_is_error:
            messagebox.showerror(self.export_message_title, self.export_message_text)
        else:
            messagebox.showinfo(self.export_message_title, self.export_message_text)

    def stl_worker(self, filepath, cfg):
        try:
            tri_count = write_binary_stl_fast(filepath, cfg)
            self.export_is_error = False
            self.export_message_title = "Экспорт STL завершен"
            count_text = f"{tri_count:,}".replace(",", " ")
            self.export_message_text = f"Файл STL создан, треугольников: {count_text}\n{filepath}"
        except Exception as exc:
            self.export_is_error = True
            self.export_message_title = "Ошибка экспорта"
            self.export_message_text = str(exc)
        self.after(0, self.show_export_result)

    def export_stl_action(self):
        cfg = self.get_current_config()
        dia = int(cfg["blade"]["span_radius_mm"] * 2.0)
        pitch = int(cfg["blade"]["pitch_mm"])
        blades = int(cfg["blade"]["num_blades"])
        filepath = filedialog.asksaveasfilename(
            title="Экспорт пропеллера в STL",
            defaultextension=".stl",
            filetypes=[("STL Mesh", "*.stl")],
            initialfile=f"propeller_{dia}x{pitch}_{blades}B.stl",
        )
        if not filepath:
            return

        t = threading.Thread(target=self.stl_worker, args=(filepath, cfg), daemon=True)
        t.start()

    def on_select_preset(self, _event):
        name = self.preset_combo.get()
        if name in self.presets:
            self.apply_config_to_vars(self.presets[name])
            self.redraw_preview()

    def confirm_save_preset(self):
        if self.new_preset_name_var is None:
            return
        nm = self.new_preset_name_var.get().strip()
        if nm:
            self.presets[nm] = self.get_current_config()
            self.preset_combo["values"] = list(self.presets.keys())
            self.preset_combo.set(nm)
            self.save_presets_to_disk()
            if self.preset_dialog is not None:
                self.preset_dialog.destroy()

    def save_current_preset(self):
        cfg = self.get_current_config()
        dia = int(cfg["blade"]["span_radius_mm"] * 2.0)
        pitch = int(cfg["blade"]["pitch_mm"])

        win = tk.Toplevel(self)
        win.title("Сохранить пресет в JSON")
        win.geometry("360x150")
        win.configure(bg="#f8fafc")
        ttk.Label(win, text="Название нового пресета:").pack(padx=14, pady=(14, 4), anchor=tk.W)

        name_var = tk.StringVar(value=f"Custom {dia}x{pitch}")
        ttk.Entry(win, textvariable=name_var, width=38).pack(padx=14, pady=4)

        self.preset_dialog = win
        self.new_preset_name_var = name_var
        ttk.Button(win, text="Сохранить в presets.json", style="Accent.TButton", command=self.confirm_save_preset).pack(pady=10)

    def save_presets_to_disk(self):
        serialized = {}
        for k in self.presets:
            serialized[k] = copy_config(self.presets[k])
        f = open(self.presets_file, "w", encoding="utf-8")
        json.dump({"presets": serialized}, f, ensure_ascii=False, indent=2)
        f.close()

    def load_presets_from_disk(self, silent):
        if os.path.isfile(self.presets_file):
            try:
                f = open(self.presets_file, "r", encoding="utf-8")
                data = json.load(f)
                f.close()
                if isinstance(data, dict) and "presets" in data:
                    loaded = data["presets"]
                else:
                    loaded = data
                if isinstance(loaded, dict):
                    for k in loaded:
                        v = loaded[k]
                        if isinstance(v, dict):
                            self.presets[k] = load_config_from_dict(v)
            except Exception as exc:
                if not silent:
                    messagebox.showwarning("Чтение JSON", f"Не удалось прочитать пресеты: {exc}")

    def import_presets_json(self):
        path = filedialog.askopenfilename(title="Загрузить пресеты JSON", filetypes=[("JSON Presets", "*.json")])
        if not path:
            return
        self.presets_file = path
        self.load_presets_from_disk(False)
        names = list(self.presets.keys())
        self.preset_combo["values"] = names
        if len(names) > 0:
            self.preset_combo.current(0)
            self.on_select_preset(None)


if __name__ == "__main__":
    app = PropellerStudioApp(CONTROL_PANEL)
    app.mainloop()
