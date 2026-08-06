import json
import os
import bpy


# ── Utility functions ──────────────────────────────────────────────────────


def parse_lip_sync_json(json_path):
    """Parse a Rhubarb lip sync JSON file and return the mouthCues list.

    Each cue has the shape: {"start": float, "end": float, "value": str}.
    """
    with open(json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data.get('mouthCues', [])


def parse_lip_sync_tsv(tsv_path):
    """Parse a Cherry Lip Sync TSV file and return the mouthCues list.

    TSV format: timestamp (seconds) \\t phoneme (A-K or X) per line.
    Each cue has the shape: {"start": float, "end": float, "value": str}.
    """
    entries = []
    with open(tsv_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split('\t')
            if len(parts) >= 2:
                try:
                    start = float(parts[0])
                    value = parts[1].strip()
                    entries.append({'start': start, 'value': value})
                except ValueError:
                    continue

    # Convert to mouthCues with end time = next entry's start time
    mouth_cues = []
    for i, entry in enumerate(entries):
        if i + 1 < len(entries):
            end = entries[i + 1]['start']
        else:
            end = entry['start'] + 0.1  # fallback duration for last cue
        mouth_cues.append({
            'start': entry['start'],
            'end': end,
            'value': entry['value'],
        })
    return mouth_cues


def parse_lip_sync_file(file_path):
    """Auto-detect file format (.json or .tsv) and parse accordingly.

    Returns the mouthCues list.
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext == '.tsv':
        return parse_lip_sync_tsv(file_path)
    else:
        return parse_lip_sync_json(file_path)


def get_scene_fps(scene):
    """Return the effective FPS from the scene settings."""
    return scene.render.fps / scene.render.fps_base


def _calc_change_duration(start, end):
    """Compute change_duration = (end - start) / 3, capped at 0.5 s."""
    duration = (end - start) / 3.0
    return min(duration, 0.5)


# ── Core apply function ────────────────────────────────────────────────────


def apply_lip_sync_to_mesh(mesh_obj, mouth_cues, mapping, audio_offset=0):
    """Apply mouth-cue data to a mesh's shape keys by inserting keyframes.

    实现方式：先解析/收集数据（每个 shape key 的帧 + 值），
    再一次性地批量写入 fcurve 关键帧点，避免逐帧 keyframe_insert 的低效做法。

    Args:
        mesh_obj:      The Blender mesh object (must have shape keys).
        mouth_cues:    List of dicts [{start, end, value}, ...].
        mapping:       Dict {phoneme: shape_key_name} (A-H → shape key).
        audio_offset:  Optional global frame offset (default 0).
    """
    if not mesh_obj.data.shape_keys:
        return

    scene = bpy.context.scene
    fps = get_scene_fps(scene)
    key_blocks = mesh_obj.data.shape_keys.key_blocks

    # ── Step 1: temporarily disable auto-keyframe ──────────────────────
    use_auto_key = scene.tool_settings.use_keyframe_insert_auto
    scene.tool_settings.use_keyframe_insert_auto = False

    # ── Step 2: clear existing animation and reset all shape keys to 0 ─
    clear_shape_key_animation(mesh_obj)
    for kb in key_blocks:
        kb.value = 0.0

    # ── Step 3: pre-compute change_duration for ALL cues (incl. X) ────
    for cue in mouth_cues:
        cue['_change_duration'] = _calc_change_duration(
            cue['start'], cue['end'])

    # ── Step 4: filter out X cues ──────────────────────────────────────
    non_x_cues = [c for c in mouth_cues if c.get('value') != 'X']
    if not non_x_cues:
        scene.tool_settings.use_keyframe_insert_auto = use_auto_key
        return

    # ── Step 5: collect per-shape-key keyframe data ────────────────────
    # shape_data: {shape_key_name: {"frames": [], "values": []}}
    shape_data = {}
    for i, cue in enumerate(non_x_cues):
        phoneme = cue['value']
        shape_key_name = mapping.get(phoneme, '')
        if not shape_key_name or shape_key_name not in key_blocks:
            continue

        start = cue['start']
        end = cue['end']
        change_dur = cue['_change_duration']

        # Find the actual preceding cue in the original mouth_cues list
        idx_in_full = next(j for j, c in enumerate(mouth_cues) if c is cue)
        if idx_in_full > 0:
            pre_change_dur = mouth_cues[idx_in_full - 1]['_change_duration']
        else:
            pre_change_dur = change_dur  # first cue, fall back to current

        entry = shape_data.setdefault(
            shape_key_name, {"frames": [], "values": []})

        # Frame 1 — fade-in start (value = 0.0)
        t1 = max(0.0, start - pre_change_dur)
        entry["frames"].append(int(t1 * fps) + audio_offset)
        entry["values"].append(0.0)

        # Frame 2 — fade-in complete / hold start (value = 1.0)
        entry["frames"].append(int(start * fps) + audio_offset)
        entry["values"].append(1.0)

        # Frame 3 — hold end / fade-out start (value = 1.0)
        t3 = end - change_dur
        entry["frames"].append(int(t3 * fps) + audio_offset)
        entry["values"].append(1.0)

        # Frame 4 — fade-out complete (value = 0.0)
        entry["frames"].append(int(end * fps) + audio_offset)
        entry["values"].append(0.0)

    # ── Step 6: batch write all shape-key keyframes ───────────────────
    shape_keys = mesh_obj.data.shape_keys
    if not shape_keys.animation_data:
        shape_keys.animation_data_create()
    if not shape_keys.animation_data.action:
        shape_keys.animation_data.action = bpy.data.actions.new(
            f"{mesh_obj.name}_lip_sync")

    for shape_key_name, entry in shape_data.items():
        # 相邻 cue 若映射到同一 shape key，帧序可能回退（等同原 keyframe_insert
        # 的自动排序），按帧排序后再批量写入以保证曲线正确。
        pairs = sorted(zip(entry["frames"], entry["values"]))
        frames = [p[0] for p in pairs]
        values = [p[1] for p in pairs]

        shape_fcurve = get_or_create_fcurve(
            shape_keys, f'key_blocks["{shape_key_name}"].value')
        write_fcurve_points(shape_fcurve, zip(frames, values))

    # ── Step 7: restore auto-keyframe setting ──────────────────────────
    scene.tool_settings.use_keyframe_insert_auto = use_auto_key


# ── Helper functions ───────────────────────────────────────────────────────


def get_or_create_fcurve(datablock, data_path, index=0):
    """
    在datablock的动画action中查找或创建一条fcurve（兼容 Blender 4.x 与 5.x）

    Blender 5.0 起 Action 不再暴露 fcurves 集合，需使用
    Action.fcurve_ensure_for_datablock() 来确保 F-Curve 存在（该 API 自 4.4 起提供）；
    旧版本（4.4 之前）则直接使用 action.fcurves 查找或创建。
    这里采用"特性检测"而非版本号判断：直接看 API 是否存在，对 4.x / 5.x 都通用。
    前提：datablock.animation_data.action 已存在（由调用方先创建并赋值）。

    参数:
    datablock: 被动画的数据块（如 obj.data.shape_keys、obj）
    data_path: fcurve的data_path
    index: fcurve的index（数组属性下标）
    """
    anim_data = datablock.animation_data
    if anim_data is None or anim_data.action is None:
        return None
    action = anim_data.action

    # 优先使用新版 API（Blender 4.4+）
    ensure = getattr(action, 'fcurve_ensure_for_datablock', None)
    if ensure is not None:
        return ensure(datablock, data_path, index=index)

    # 旧版 API：在 action.fcurves 中查找或创建
    for fcurve in action.fcurves:
        if fcurve.data_path == data_path and fcurve.array_index == index:
            return fcurve
    return action.fcurves.new(data_path, index=index)


def write_fcurve_points(fcurve, keyframes, clear_existing=True):
    """
    批量写入fcurve的关键帧点（比逐帧 frame_set + keyframe_insert 快得多）

    参数:
    fcurve: fcurve对象
    keyframes: 可迭代的 (frame, value) 序列
    clear_existing: 是否先清空该fcurve上已有的关键帧点
    """
    if fcurve is None:
        return
    keyframes = list(keyframes)
    if not keyframes:
        return
    if clear_existing:
        fcurve.keyframe_points.clear()

    points = fcurve.keyframe_points
    points.add(count=len(keyframes))
    for point, (frame, value) in zip(points, keyframes):
        point.co = (float(frame), float(value))
        # VECTOR 手柄 + BEZIER 插值：接近原 keyframe_insert 的默认表现，且不会过冲
        point.interpolation = 'BEZIER'
        point.handle_left_type = 'VECTOR'
        point.handle_right_type = 'VECTOR'
    fcurve.update()


def clear_shape_key_animation(mesh_obj):
    """Remove all animation data from the shape keys.

    In Blender 5.0, Action uses a layered system (Action.layers →
    ActionLayer → ActionKeyframeStrip → fcurves), so the old
    action.fcurves access no longer works. Instead we disconnect the
    action entirely — Blender will create a fresh one on next write.
    """
    if not mesh_obj.data.shape_keys:
        return
    sk = mesh_obj.data.shape_keys
    if sk.animation_data:
        sk.animation_data.action = None
