#!/usr/bin/env python3
"""Convert Hamsterball .MESHWORLD / .MESH files to Wavefront .OBJ (+ .MTL).

The binary layout was reverse-engineered from the game data and cross-checked
against the community Blender add-on "Meshworld-Blender":

  MESHWORLD:
    s32 ref_point_count
      per ref point: string name, vec3 pos, vec3 rot, s32 has_color
        if has_color == 1: vec4 ambient, vec4 diffuse, vec4 specular,
                           vec4 emissive, f32 power, s32 has_reflection,
                           s32 has_image, [string texture]
    s32 spline_count
      per spline: string name, s32 point_count, vec3[point_count]
    s32 light_count
      per light: s32 type, vec3 position, vec3 direction, vec3 color
    vec3 background, vec3 ambient
    s32 vertex_count
      per vertex: f32 X,Y,Z, NX,NY,NZ, U,V   (Y is up)
    vec3 root_bounds_min, vec3 root_bounds_max
    s32 top_level_node_count
      per node (recursive octree):
        byte[24] bounds
        s32 child_count
        if child_count == 0: s32 geom_count
        per geom:
          string name
          vec4 ambient, vec4 diffuse, vec4 specular, vec4 emissive
          f32 power, s32 has_reflection
          s32 has_texture, [string texture]
          s32 strip_count
          per strip: s32 triangle_count, s32 vertex_offset
        then child_count child nodes

  MESH:
    u32 group_count
      per group:
        string name, vec3 center, f32[16] material (4x RGBA)
        f32 power, u32 has_reflection, u32 has_texture, [string texture]
        u32 strip_count
        per strip: u32 triangle_count, (triangle_count + 2) vertices of 32 bytes
    final: vec3 bbox_min, vec3 bbox_max

Both formats store geometry as triangle strips.  Strip triangle winding
alternates.  This tool reproduces the same winding as the Blender add-on.

Usage:
    python meshworld2obj.py Levels/Arena-Beginner.MESHWORLD
    python meshworld2obj.py Meshes/Sphere.MESH -o Sphere.obj
    python meshworld2obj.py Levels/*.MESHWORLD -d out_dir

Options:
    -o/--output   output .obj path (single input only)
    -d/--outdir   output directory (multiple inputs)
    -s/--scale    uniform scale (default 0.02 == /50, like the Blender add-on)
    --raw         keep original units (same as --scale 1)
    --swap-yz     map (x, y, z) -> (x, z, y), for Z-up pipelines
    --no-mtl      do not write a .mtl / do not emit usemtl
"""

from __future__ import annotations

import argparse
import glob
import os
import struct
import sys

VERTEX_SIZE = 32


# --------------------------------------------------------------------------
# binary reader
# --------------------------------------------------------------------------
class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def _read(self, fmt: str):
        size = struct.calcsize(fmt)
        if self.pos + size > len(self.data):
            raise EOFError("unexpected end of file at 0x%X" % self.pos)
        value = struct.unpack_from(fmt, self.data, self.pos)[0]
        self.pos += size
        return value

    def u32(self) -> int:
        return self._read("<I")

    def s32(self) -> int:
        return self._read("<i")

    def f32(self) -> float:
        return self._read("<f")

    def vec3(self):
        return (self.f32(), self.f32(), self.f32())

    def vec4(self):
        return (self.f32(), self.f32(), self.f32(), self.f32())

    def string(self) -> str:
        length = self.s32()
        if length <= 0:
            return ""
        raw = self.data[self.pos:self.pos + length]
        self.pos += length
        return raw.split(b"\x00")[0].decode("latin-1", errors="replace")

    def bytes(self, n: int) -> bytes:
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def vertex(self):
        v = struct.unpack_from("<8f", self.data, self.pos)
        self.pos += VERTEX_SIZE
        return {"X": v[0], "Y": v[1], "Z": v[2],
                "NX": v[3], "NY": v[4], "NZ": v[5],
                "U": v[6], "V": v[7]}


# --------------------------------------------------------------------------
# MESHWORLD
# --------------------------------------------------------------------------
def read_ref_points(r: Reader):
    count = r.s32()
    points = []
    for _ in range(count):
        name = r.string()
        pos = r.vec3()
        rot = r.vec3()
        has_color = r.s32()
        props = None
        if has_color == 1:
            props = {
                "ambient": r.vec4(),
                "diffuse": r.vec4(),
                "specular": r.vec4(),
                "emissive": r.vec4(),
                "power": r.f32(),
                "has_reflection": r.s32(),
            }
            if r.s32() == 1:
                props["texture"] = r.string()
        points.append({"name": name, "pos": pos, "rot": rot, "props": props})
    return points


def read_splines(r: Reader):
    count = r.s32()
    splines = []
    for _ in range(count):
        name = r.string()
        point_count = r.s32()
        points = [r.vec3() for _ in range(point_count)]
        splines.append({"name": name, "points": points})
    return splines


def read_lights(r: Reader):
    count = r.s32()
    lights = []
    for _ in range(count):
        lights.append({
            "type": r.s32(),
            "position": r.vec3(),
            "direction": r.vec3(),
            "color": r.vec3(),
        })
    return lights


def read_geom(r: Reader):
    geom = {
        "name": r.string(),
        "ambient": r.vec4(),
        "diffuse": r.vec4(),
        "specular": r.vec4(),
        "emissive": r.vec4(),
        "power": r.f32(),
        "has_reflection": r.s32(),
        "strips": [],
    }
    has_texture = r.s32()
    if has_texture != 0:
        geom["texture"] = r.string()
    strip_count = r.s32()
    for _ in range(strip_count):
        geom["strips"].append({
            "triangle_count": r.s32(),
            "vertex_offset": r.s32(),
        })
    return geom


def read_mesh_node(r: Reader):
    r.bytes(24)                       # octree bounds
    child_count = r.s32()
    geom_count = 0
    if child_count == 0:
        geom_count = r.s32()

    node = {"geoms": [], "children": []}
    for _ in range(geom_count):
        node["geoms"].append(read_geom(r))

    for _ in range(child_count):
        node["children"].append(read_mesh_node(r))
    return node


def read_meshworld(data: bytes):
    r = Reader(data)
    ref_points = read_ref_points(r)
    splines = read_splines(r)
    lights = read_lights(r)
    background = r.vec3()
    ambient = r.vec3()
    vertex_count = r.s32()
    verts = [r.vertex() for _ in range(vertex_count)]
    root_min = r.vec3()
    root_max = r.vec3()
    node_count = r.s32()
    if node_count == 0:
        # Some worlds (e.g. Arena-Stands) are stored as one flat root node:
        # a geometry count followed directly by the geometry records.
        geom_count = r.s32()
        nodes = [{"geoms": [read_geom(r) for _ in range(geom_count)],
                  "children": []}]
    else:
        nodes = [read_mesh_node(r) for _ in range(node_count)]
    return {
        "ref_points": ref_points,
        "splines": splines,
        "lights": lights,
        "background": background,
        "ambient": ambient,
        "verts": verts,
        "root_min": root_min,
        "root_max": root_max,
        "nodes": nodes,
    }


# --------------------------------------------------------------------------
# MESH
# --------------------------------------------------------------------------
def read_mesh(data: bytes):
    r = Reader(data)
    group_count = r.u32()
    groups = []
    for _ in range(group_count):
        group = {
            "name": r.string(),
            "center": r.vec3(),
            "ambient": r.vec4(),
            "diffuse": r.vec4(),
            "specular": r.vec4(),
            "emissive": r.vec4(),
            "power": r.f32(),
            "has_reflection": r.u32(),
            "strips": [],
        }
        has_texture = r.u32()
        if has_texture:
            group["texture"] = r.string()
        strip_count = r.u32()
        for _ in range(strip_count):
            triangle_count = r.u32()
            strip_verts = [r.vertex() for _ in range(triangle_count + 2)]
            group["strips"].append({
                "triangle_count": triangle_count,
                "verts": strip_verts,
            })
        groups.append(group)
    bbox_min = r.vec3()
    bbox_max = r.vec3()
    return {"groups": groups, "bbox_min": bbox_min, "bbox_max": bbox_max}


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def strip_triangles(triangle_count: int, vertex_offset: int, vert_count: int):
    """Yield (i0, i1, i2) for a global-vertex triangle strip."""
    for i in range(triangle_count):
        i0 = vertex_offset + i
        i1 = i0 + 1
        i2 = i0 + 2
        if i2 >= vert_count:
            continue
        if i % 2 == 0:
            yield (i2, i1, i0)
        else:
            yield (i1, i2, i0)


def strip_triangles_local(triangle_count: int):
    """Same winding, for strips that carry their own vertices."""
    for i in range(triangle_count):
        if i % 2 == 0:
            yield (i + 2, i + 1, i)
        else:
            yield (i + 1, i + 2, i)


class VertexCache:
    """Deduplicate (pos, normal, uv) so the OBJ stays reasonably small."""

    def __init__(self, scale: float, swap_yz: bool):
        self.scale = scale
        self.swap_yz = swap_yz
        self.verts = []
        self.normals = []
        self.uvs = []
        self.map = {}

    def add(self, v):
        key = (v["X"], v["Y"], v["Z"], v["NX"], v["NY"], v["NZ"], v["U"], v["V"])
        cached = self.map.get(key)
        if cached is not None:
            return cached

        x, y, z = v["X"] * self.scale, v["Y"] * self.scale, v["Z"] * self.scale
        nx, ny, nz = v["NX"], v["NY"], v["NZ"]
        if self.swap_yz:
            y, z = z, y
            ny, nz = nz, ny

        vi = len(self.verts) + 1
        self.verts.append((x, y, z))
        self.normals.append((nx, ny, nz))
        self.uvs.append((v["U"], v["V"]))
        self.map[key] = vi
        return vi


def sanitize(name: str, fallback: str) -> str:
    name = (name or "").strip().replace("\n", "_")
    for ch in ' \t/\\':
        name = name.replace(ch, "_")
    return name or fallback


class ObjBuilder:
    def __init__(self, mtl_name: str | None):
        self.lines = []
        self.mtl_name = mtl_name
        self.mtl_lines = []
        self.materials = {}
        self.object_index = 0

    def header(self):
        self.lines.append("# Converted from Hamsterball MESH/MESHWORLD")
        if self.mtl_name:
            self.lines.append("mtllib %s" % self.mtl_name)
        self.lines.append("")

    def material(self, key, name, diffuse, specular, ambient, emissive,
                 power, texture_rel):
        if not self.mtl_name or key in self.materials:
            return
        self.materials[key] = name
        m = self.mtl_lines
        m.append("newmtl %s" % name)
        d = (diffuse[0], diffuse[1], diffuse[2])
        a = (ambient[0], ambient[1], ambient[2])
        s = (specular[0], specular[1], specular[2])
        e = (emissive[0], emissive[1], emissive[2])
        m.append("Ka %.6f %.6f %.6f" % a)
        m.append("Kd %.6f %.6f %.6f" % d)
        m.append("Ks %.6f %.6f %.6f" % s)
        m.append("Ke %.6f %.6f %.6f" % e)
        m.append("Ns %.3f" % max(0.0, power))
        if texture_rel:
            m.append("map_Kd %s" % texture_rel.replace("\\", "/"))
        m.append("")

    def emit(self, name, cache: VertexCache, faces, material_key=None,
             material_name=None):
        self.object_index += 1
        self.lines.append("o %s" % sanitize(name, "part_%d" % self.object_index))
        if material_key is not None and self.mtl_name:
            self.lines.append("usemtl %s" % material_key)

        base_v = self._base_v
        base_t = self._base_t
        base_n = self._base_n
        for x, y, z in cache.verts:
            self.lines.append("v %.6f %.6f %.6f" % (x, y, z))
        for u, v in cache.uvs:
            self.lines.append("vt %.6f %.6f" % (u, v))
        for x, y, z in cache.normals:
            self.lines.append("vn %.6f %.6f %.6f" % (x, y, z))
        for f in faces:
            a, b, c = f[0] + base_v, f[1] + base_v, f[2] + base_v
            ta, tb, tc = f[0] + base_t, f[1] + base_t, f[2] + base_t
            na, nb, nc = f[0] + base_n, f[1] + base_n, f[2] + base_n
            self.lines.append("f %d/%d/%d %d/%d/%d %d/%d/%d" % (
                a, ta, na, b, tb, nb, c, tc, nc))
        self.lines.append("")
        self._base_v += len(cache.verts)
        self._base_t += len(cache.uvs)
        self._base_n += len(cache.normals)

    def reset_bases(self):
        self._base_v = 0
        self._base_t = 0
        self._base_n = 0


def find_texture(texture_name, source_path, custom_dir=""):
    if not texture_name:
        return None
    base = texture_name
    for ext in (".bmp", ".png", ".tga", ".jpg", ".jpeg"):
        if base.lower().endswith(ext):
            base = base[:-len(ext)]
            break
    here = os.path.dirname(os.path.abspath(source_path))
    parent = os.path.dirname(here)
    dirs = []
    if custom_dir:
        dirs.append(custom_dir)
    dirs += [os.path.join(parent, "Textures"), os.path.join(parent, "textures"),
             os.path.join(here, "Textures"), os.path.join(here, "textures")]
    for d in dirs:
        for ext in (".png", ".bmp", ".tga", ".jpg", ".jpeg"):
            candidate = os.path.join(d, base + ext)
            if os.path.isfile(candidate):
                return candidate
        candidate = os.path.join(d, texture_name)
        if os.path.isfile(candidate):
            return candidate
    return None


def relative_texture(texture_path, obj_dir):
    try:
        return os.path.relpath(texture_path, obj_dir)
    except ValueError:
        return texture_path


# --------------------------------------------------------------------------
# conversion
# --------------------------------------------------------------------------
def convert_meshworld(path, out_obj, scale, swap_yz, write_mtl,
                      custom_texture_dir=""):
    with open(path, "rb") as f:
        data = f.read()
    world = read_meshworld(data)
    verts = world["verts"]

    mtl_name = os.path.splitext(os.path.basename(out_obj))[0] + ".mtl"
    obj = ObjBuilder(mtl_name if write_mtl else None)
    obj.reset_bases()
    obj.header()

    obj_dir = os.path.dirname(os.path.abspath(out_obj))

    def walk(node, path_name=""):
        for geom_index, geom in enumerate(node["geoms"]):
            name = geom["name"] or path_name or ""
            if not name:
                texture = geom.get("texture", "")
                name = (os.path.splitext(os.path.basename(texture))[0]
                        if texture else "geom_%d" % (geom_index + 1))
            cache = VertexCache(scale, swap_yz)
            faces = []
            for strip in geom["strips"]:
                tc = strip["triangle_count"]
                off = strip["vertex_offset"]
                for tri in strip_triangles(tc, off, len(verts)):
                    faces.append(tuple(cache.add(verts[i]) for i in tri))
            if not faces:
                continue

            key = None
            if write_mtl:
                key = sanitize(name, "mat")
                suffix = 1
                while key in obj.materials:
                    suffix += 1
                    key = "%s_%d" % (sanitize(name, "mat"), suffix)
                tex_path = find_texture(geom.get("texture", ""), path,
                                        custom_texture_dir)
                tex_rel = relative_texture(tex_path, obj_dir) if tex_path else None
                obj.material(key, key, geom["diffuse"], geom["specular"],
                             geom["ambient"], geom["emissive"],
                             geom["power"], tex_rel)
            obj.emit(name, cache, faces, key, name)

        for child in node["children"]:
            walk(child, path_name)

    for node in world["nodes"]:
        walk(node)

    if not obj.lines or not any(line.startswith("f ") for line in obj.lines):
        raise SystemExit("No geometry found in %s" % path)

    with open(out_obj, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(obj.lines))
        f.write("\n")

    if write_mtl:
        with open(os.path.join(obj_dir, mtl_name), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write("\n".join(obj.mtl_lines))
            f.write("\n")

    return {
        "vertices": len(verts),
        "objects": obj.object_index,
        "faces": sum(1 for line in obj.lines if line.startswith("f ")),
        "ref_points": len(world["ref_points"]),
        "splines": len(world["splines"]),
        "lights": len(world["lights"]),
    }


def convert_mesh(path, out_obj, scale, swap_yz, write_mtl,
                 custom_texture_dir=""):
    with open(path, "rb") as f:
        data = f.read()
    mesh = read_mesh(data)

    mtl_name = os.path.splitext(os.path.basename(out_obj))[0] + ".mtl"
    obj = ObjBuilder(mtl_name if write_mtl else None)
    obj.reset_bases()
    obj.header()
    obj_dir = os.path.dirname(os.path.abspath(out_obj))

    for index, group in enumerate(mesh["groups"], 1):
        cache = VertexCache(scale, swap_yz)
        faces = []
        local = [cache.add(v) for strip in group["strips"] for v in strip["verts"]]
        cursor = 0
        for strip in group["strips"]:
            tc = strip["triangle_count"]
            for a, b, c in strip_triangles_local(tc):
                faces.append((local[cursor + a], local[cursor + b],
                              local[cursor + c]))
            cursor += len(strip["verts"])
        if not faces:
            continue

        name = group["name"] or "group_%d" % index
        key = None
        if write_mtl:
            key = sanitize(name, "mat_%d" % index)
            suffix = 1
            base_key = key
            while key in obj.materials:
                suffix += 1
                key = "%s_%d" % (base_key, suffix)
            tex_path = find_texture(group.get("texture", ""), path,
                                    custom_texture_dir)
            tex_rel = relative_texture(tex_path, obj_dir) if tex_path else None
            obj.material(key, key, group["diffuse"], group["specular"],
                         group["ambient"], group["emissive"],
                         group["power"], tex_rel)
        obj.emit(name, cache, faces, key, name)

    if not any(line.startswith("f ") for line in obj.lines):
        raise SystemExit("No geometry found in %s" % path)

    with open(out_obj, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(obj.lines))
        f.write("\n")
    if write_mtl:
        with open(os.path.join(obj_dir, mtl_name), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write("\n".join(obj.mtl_lines))
            f.write("\n")

    return {
        "vertices": sum(len(s["verts"]) for g in mesh["groups"]
                        for s in g["strips"]),
        "objects": obj.object_index,
        "faces": sum(1 for line in obj.lines if line.startswith("f ")),
        "ref_points": 0,
        "splines": 0,
        "lights": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Convert Hamsterball .MESHWORLD/.MESH to .OBJ")
    parser.add_argument("inputs", nargs="+", help=".MESHWORLD or .MESH file(s)")
    parser.add_argument("-o", "--output", help="output .obj (single input)")
    parser.add_argument("-d", "--outdir", help="output directory")
    parser.add_argument("-s", "--scale", type=float, default=0.02,
                        help="uniform scale (default 0.02, like the Blender add-on)")
    parser.add_argument("--raw", action="store_true",
                        help="keep original units (scale 1.0)")
    parser.add_argument("--swap-yz", action="store_true",
                        help="map (x, y, z) to (x, z, y)")
    parser.add_argument("--no-mtl", action="store_true",
                        help="do not write materials / .mtl")
    parser.add_argument("--textures", default="",
                        help="extra texture search directory")
    args = parser.parse_args(argv)

    scale = 1.0 if args.raw else args.scale
    paths = []
    for pattern in args.inputs:
        matches = glob.glob(pattern)
        paths.extend(matches if matches else [pattern])

    if args.output and len(paths) > 1:
        parser.error("-o/--output only works with one input file")

    exit_code = 0
    for path in paths:
        if not os.path.isfile(path):
            print("skip (not found): %s" % path, file=sys.stderr)
            exit_code = 1
            continue

        if args.output:
            out_obj = args.output
        else:
            out_dir = args.outdir or os.path.dirname(os.path.abspath(path))
            out_obj = os.path.join(
                out_dir, os.path.splitext(os.path.basename(path))[0] + ".obj")

        os.makedirs(os.path.dirname(os.path.abspath(out_obj)), exist_ok=True)
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext == ".meshworld":
                stats = convert_meshworld(path, out_obj, scale, args.swap_yz,
                                          not args.no_mtl, args.textures)
            elif ext == ".mesh":
                stats = convert_mesh(path, out_obj, scale, args.swap_yz,
                                     not args.no_mtl, args.textures)
            else:
                print("skip (unsupported extension): %s" % path, file=sys.stderr)
                continue
        except Exception as exc:  # noqa: BLE001 - CLI tool
            print("failed: %s: %s" % (path, exc), file=sys.stderr)
            exit_code = 1
            continue

        print("%s -> %s  (%d objects, %d faces, %d input verts, "
              "%d refs, %d splines, %d lights)" % (
                  os.path.basename(path), out_obj, stats["objects"],
                  stats["faces"], stats["vertices"], stats["ref_points"],
                  stats["splines"], stats["lights"]))

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
