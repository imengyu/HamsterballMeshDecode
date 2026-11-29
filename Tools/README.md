# Hamsterball MESH / MESHWORLD → OBJ

`meshworld2obj.py` converts the game's `.MESHWORLD` (level/world) and `.MESH`
(single model) files to standard Wavefront `.OBJ` + `.MTL`.

No Blender or game installation code is needed; it is plain Python 3.

## Quick start

```powershell
# One level (writes Exports\Arena-Beginner.obj and .mtl)
python Tools\meshworld2obj.py "Levels\Arena-Beginner.MESHWORLD" -o "Exports\Arena-Beginner.obj"

# One model
python Tools\meshworld2obj.py "Meshes\Sphere.MESH" -d "Exports"

# Every level and model
python Tools\meshworld2obj.py "Levels\*.MESHWORLD" "Meshes\*.MESH" -d "Exports"
```

Options:

| Option | Meaning |
| --- | --- |
| `-o FILE` | output `.obj` path (single input) |
| `-d DIR` | output directory (batch) |
| `-s N` | uniform scale, default `0.02` (= 1/50, same as the Blender add-on) |
| `--raw` | keep original game units |
| `--swap-yz` | map `(x,y,z)` to `(x,z,y)` for Z-up tools |
| `--no-mtl` | geometry only |
| `--textures DIR` | extra texture search directory |

The game stores Y as the up axis, so the OBJ is written with Y up and the
original game coordinates divided by 50 by default. Textures are looked up in
`../Textures` relative to the level/model file and referenced from the MTL.

## Format summary

All integers/floats are little-endian. Strings are `int32 length` (including
the trailing NUL) followed by the bytes.

### MESHWORLD

```
s32 reference_point_count
  per point:
    string name
    vec3   position
    vec3   rotation (degrees, Z/Y/X)
    s32    has_material
    if has_material == 1:
      vec4 ambient, vec4 diffuse, vec4 specular, vec4 emissive
      f32  power
      s32  has_reflection
      s32  has_texture
      if has_texture == 1: string texture

s32 spline_count
  per spline: string name, s32 point_count, vec3[point_count]

s32 light_count
  per light: s32 type, vec3 position, vec3 direction, vec3 color

vec3 background_color
vec3 ambient_color

s32 vertex_count
  per vertex (32 bytes):
    f32 X, Y, Z          # Y is up
    f32 NX, NY, NZ
    f32 U, V

vec3 root_bound_min
vec3 root_bound_max

s32 top_level_node_count
  if 0:
    # flat world (e.g. Arena-Stands): one implicit root node
    s32 geometry_count
    geometry[geometry_count]
  else:
    node[top_level_node_count]

node (octree):
  byte[24] bounds
  s32 child_count
  if child_count == 0: s32 geometry_count
  geometry[geometry_count]
  node[child_count]

geometry:
  string name
  vec4 ambient, vec4 diffuse, vec4 specular, vec4 emissive
  f32 power
  s32 has_reflection
  s32 has_texture
  if has_texture == 1: string texture
  s32 strip_count
  per strip:
    s32 triangle_count
    s32 vertex_offset
```

Geometry is stored as **triangle strips** over the global vertex pool:

```
for i in 0 .. triangle_count-1:
    a = vertex_offset + i
    b = a + 1
    c = a + 2
    even i: triangle (c, b, a)
    odd  i: triangle (b, c, a)
```

### MESH

```
u32 group_count
  per group:
    string name
    vec3 center
    f32[16] material (ambient RGBA, diffuse RGBA, specular RGBA, emissive RGBA)
    f32 power
    u32 has_reflection
    u32 has_texture
    if has_texture: string texture
    u32 strip_count
    per strip:
      u32 triangle_count
      (triangle_count + 2) vertices of 32 bytes (same vertex layout)
vec3 bbox_min
vec3 bbox_max
```

`.MESH` strips carry their own vertices, so no index pool is involved.

## Validation

The converter was checked against the game's own compiled `.cached` files:

| File | converted triangles | `.cached` triangles |
| --- | ---: | ---: |
| `MouseTrap.MESHWORLD` | 202 | 202 |
| `Arena-Stands.MESHWORLD` | 242 | 242 |
| `arena-expert.MESHWORLD` | 723 | 723 |
| `Sphere.MESH` | 188 | 188 |

All 86 `.MESHWORLD` and 33 `.MESH` files in this installation convert without
errors.
