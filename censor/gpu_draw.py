"""The censor drawn on the graphics card (Direct3D 11 through ctypes: nothing to compile).

The older way (worker.make_patches -> overlay.set_patches) works every shape and mosaic out on the
processor, hands pictures of them to Qt, and Qt copies them to the screen: ~5 ms a drawing, up to
14. Here the worker only says what to draw - Item: where, the shape as a few layers
(shapes.layers), the style, how fast it's moving - and shaders do the rest, from the captured
picture that's on the card already (gpu_capture.SharedPicture).

Painter draws a list of Items into a texture. Card is one monitor's censor: a Painter, a window
that shows nothing but what it draws (made by overlay.py), and the newest picture. The worker calls
show() when what's censored changes; the capture thread calls picture() for every new picture, and
moving or changing areas are redrawn from it at once, moved on by their speed - before the worker
has even followed them. So a drawing is never older than the picture on screen.

When any of it fails, `error` says why and the worker goes back to the older way.

Styles look as in effects.py (the same block sizes, grids, colours and blends). What a see-through
style shows is the screen itself, not a copy of it. Only here: the edge around a censor (config.EDGES),
words on it, old shapes fading out under new ones (Card._fading), how censors come, go, wobble, pulse and
chip (lively.py), and the teases that need the mouse or redraw all the time (peek, almost, tiles, searchlight,
tide, steam, shy, puzzle, smoke, shatter, hologram).
"""
from __future__ import annotations

import collections
import ctypes
import functools
import struct
import threading
import time
from typing import NamedTuple

import numpy as np

from . import effects, lively, shapes
from .config import TEASE, TEASE_VISIBLE, color_bgr
from .d3d import (BGRA8, HR, IID_DXGI_DEVICE, IID_FACTORY2, IID_KEYED_MUTEX, IID_TEXTURE2D, R8, RGBA8, RGBA16F, RTV, SRV,
                  U32, UAV, VP, CONSTANT, Device, Mapped, TexDesc, ask, check, guid, quick,
                  release)
from .gpu import _method
from .gpu_capture import Picture

LEAD_S = None        # fixes lead_s (tests)
ANIMATED_FPS = 120   # styles that change by themselves: at most this often
CALM_FPS = 30        # the ones that only drift a little
FADE_FPS = 60          # and while a shape fades out
STALE_S = 0.1        # a moving area is moved on by its speed for at most this long

_ATLAS = (4096, 2048)  # small outlines and blobs, side by side
_BLOBS = (2048, 1024)  # melted ellipses of one drawing, side by side
_PRIMS, _ITEMS = 16384, 2048
WAIT_PX = 4            # a moving censor's new place this near the last one can wait for the next refresh
_FLOAT4 = ctypes.c_float * 4

# what the pixel shader does for a style
(NEAREST, SMOOTH, FROSTED, FLAT, STATIC, STRIPES, CHECKER, VEIL, PULSE, BLINDS, MESH, IMAGE, HEXAGONS, DOTS,
 THERMAL, GLITCH, LACE, HEARTS, PEEK, CLEARING, TILES, SEARCHLIGHT, TIDE, STEAM, PUZZLE, ASCII, OIL, CURTAIN, SMOKE,
 SHATTER, HOLOGRAM) = range(31)
_ON_CELLS = {NEAREST, SMOOTH, FROSTED, VEIL, PULSE, HEXAGONS, DOTS, THERMAL, GLITCH, PEEK,
             CLEARING, TILES, SEARCHLIGHT, TIDE, STEAM, PUZZLE, ASCII, OIL, SMOKE, SHATTER, HOLOGRAM}
_BLURRED = {SMOOTH, FROSTED, VEIL, THERMAL, CLEARING, STEAM, OIL, SMOKE}
_TRAIL = 176           # how many places the steam style's wiped trail has: all it needs till it's fogged over (_Steam)
TILE_S, SWEEP_S, TIDE_S, SHUFFLE_S = 1.7, 4.5, 9.0, 3.5  # seconds a tile's turn, a sweep, a tide, an order of pieces lasts
R16F = 54

# The mosaic: each cell the exact average of its block of the picture, across and then down (as
# effects._grid), the picture's edge repeated outside it.
_ACROSS = """
Texture2D<float4> src : register(t0); RWTexture2D<float4> dst : register(u0);
cbuffer J : register(b0) { int4 a; int4 b; int4 lim; };
[numthreads(8, 8, 1)] void main(uint3 id : SV_DispatchThreadID) {
  int2 p = id.xy; if (any(p >= b.zw)) return;
  float3 c = 0; int y = clamp(a.y + p.y, 0, lim.y - 1), x = a.x + p.x * a.z;
  for (int i = 0; i < a.z; i++) c += src.Load(int3(clamp(x + i, 0, lim.x - 1), y, 0)).rgb;
  dst[b.xy + p] = float4(c / a.z, 1);
}"""
_DOWN = """
Texture2D<float4> src : register(t0); RWTexture2D<float4> dst : register(u0);
cbuffer J : register(b0) { int4 a; int4 b; int4 lim; };
[numthreads(8, 8, 1)] void main(uint3 id : SV_DispatchThreadID) {
  int2 p = id.xy; if (any(p >= b.zw)) return;
  float3 c = 0;
  for (int i = 0; i < a.z; i++) c += src.Load(int3(a.x + p.x, a.y + p.y * a.z + i, 0)).rgb;
  dst[b.xy + p] = float4(round(c / a.z * 255) / 255, 1);
}"""
# cv2.GaussianBlur(cells, (0, 0), 1.5): 11 x 11, mirrored at the edges
_BLUR = """
Texture2D<float4> src : register(t0); RWTexture2D<float4> dst : register(u0);
cbuffer J : register(b0) { int4 a; int4 b; int4 lim; };
int mirror(int p, int n) { if (n == 1) return 0; int m = 2 * (n - 1); p = abs(p) % m; return p < n ? p : m - p; }
[numthreads(8, 8, 1)] void main(uint3 id : SV_DispatchThreadID) {
  int2 p = id.xy; if (any(p >= b.zw)) return;
  float3 c = 0; float sum = 0;
  for (int y = -5; y <= 5; y++) for (int x = -5; x <= 5; x++) {
    float k = exp(-(x * x + y * y) / 4.5);
    c += k * src.Load(int3(b.xy + int2(mirror(p.x + x, b.z), mirror(p.y + y, b.w)), 0)).rgb; sum += k;
  }
  dst[b.xy + p] = float4(c / sum, 1);
}"""

# The edge: every shape's mask at half size, blurred across and then down; how blurred it is somewhere
# says how far that is from the shapes.
_SPREAD = """
Texture2D<float> src : register(t0); RWTexture2D<float> dst : register(u0);
cbuffer J : register(b0) { int4 a; int4 b; int4 lim; };  // x, y, w, h; step, reach, sigma / 1000
[numthreads(8, 8, 1)] void main(uint3 id : SV_DispatchThreadID) {
  if (any((int2)id.xy >= a.zw)) return;
  int2 p = a.xy + id.xy; float c = 0, sum = 0, s = b.w / 1000.0;
  for (int i = -b.z; i <= b.z; i++) {
    float k = exp(-i * i / (2 * s * s));
    c += k * src.Load(int3(clamp(p + b.xy * i, 0, lim.xy - 1), 0)); sum += k;
  }
  dst[p] = c / sum;
}"""

# Ellipses melted together (shapes.Blob): drawn small and blurred across, then blurred down.
_MELT = """
struct Prim { float4 h; float4 a; float4 b; };
StructuredBuffer<Prim> prims : register(t0); RWTexture2D<float> dst : register(u0);
cbuffer J : register(b0) { int4 a; int4 b; float4 k; };  // u, v, w, h; first and end of the layers, f, reach; x, y, sigma, grow
Texture2D<float> rows : register(t1);
[numthreads(8, 8, 1)] void down(uint3 id : SV_DispatchThreadID) {
  int2 p = id.xy; if (any(p >= a.zw)) return;
  float c = 0, sum = 0;
  for (int y = -b.w; y <= b.w; y++) {
    float g = exp(-y * y / (2 * k.z * k.z)); c += g * rows.Load(int3(a.xy + p + int2(0, y + b.w), 0)); sum += g;
  }
  dst[a.xy + p] = c / sum;
}
[numthreads(8, 8, 1)] void across(uint3 id : SV_DispatchThreadID) {
  int2 p = id.xy; if (any(p >= a.zw + int2(0, 2 * b.w))) return;
  float c = 0, sum = 0;
  for (int x = -b.w; x <= b.w; x++) {
    float g = exp(-x * x / (2 * k.z * k.z)), here = 0;
    float2 q = (p + int2(x, -b.w) + 0.5) * b.z - 0.5 + k.xy;
    for (int i = b.x; i < b.y; i++) if (prims[i].h.x == 0) {
      float2 d = q - prims[i].a.xy, ax = prims[i].a.zw + k.w; float r = max(length(d / ax), 1e-5);
      here = max(here, saturate(0.5 - (r - 1) * r / max(length(d / (ax * ax)), 1e-9) / b.z));
    }
    c += g * here; sum += g;
  }
  dst[a.xy + p] = c / sum;
}"""

_SHAPES = """
struct Item { int4 rect; int4 grid; int4 cells; int4 prims; float4 c0; float4 c1; float4 f; int4 more;
  float4 act;     // lively.py: how it comes (or below 0: goes), how far along that is, how much larger, whether it chips
  float4 warp; }; // which way it hangs behind, px; the ripples' phase; the beat
struct Prim { float4 h; float4 a; float4 b; };
StructuredBuffer<Item> items : register(t0);
StructuredBuffer<Prim> prims : register(t1);
Texture2D<float4> cells : register(t2);
Texture2D<float4> smooth : register(t3);
Texture2D<float> atlas : register(t4);
Texture2D<float> grain : register(t5);
Texture2D<float> exempt : register(t6);
Texture2D<float4> picture : register(t7);
Texture2D<float> spread : register(t8);
Texture2D<float> masks : register(t9);
Texture2D<float> blobs : register(t10);
SamplerState lin : register(s0);
cbuffer F : register(b0) {
  int4 screen;   // width, height, exempt areas?, first item
  int4 area;     // the edge's: x, y, w, h
  float4 edge;   // which (config.EDGES), its width, how blurred the masks are, how far it reaches past an item
  float4 ink;    // its colour
  float4 trail[TRAIL];  // the steam and smoke styles': x, y, how wide (below 0: a new stroke; 0: no more), how clear
  float4 chip[CHIPS];   // where a piece is off: x, y, how wide (0: no more), which one it is
};

struct V { float4 pos : SV_Position; nointerpolation uint item : ITEM; };
V corners(uint v : SV_VertexID, uint n : SV_InstanceID) {
  V o; o.item = n + screen.w; Item it = items[o.item];
  float2 more = edge.w + abs(it.warp.xy) + max(it.act.z, 0) * it.rect.zw * 0.5;
  float2 p = it.rect.xy + it.prims.zw - more + (it.rect.zw + 2 * more) * float2(v & 1, v >> 1);
  o.pos = float4(p.x / screen.x * 2 - 1, 1 - p.y / screen.y * 2, 0, 1); return o;
}
// how far q is outside (+) or inside (-) an ellipse, in pixels (to first order at its edge)
float outside(float2 d, float2 ax) {
  float r = max(length(d / ax), 1e-5); return (r - 1) * r / max(length(d / (ax * ax)), 1e-9);
}
float stretched(Texture2D<float> from, Prim k, float2 q) {
  float2 d = q - k.a.xy; if (any(d < 0) || any(d >= k.a.zw)) return 0;
  float2 u = clamp((d + 0.5) / k.h.zw, 0.5, k.b.zw - 0.5), size; from.GetDimensions(size.x, size.y);
  return from.SampleLevel(lin, (k.b.xy + u) / size, 0);
}
float shape(Item it, float2 q) {
  float outer = 0, inner = 0, cut = 0, m = 0;
  for (int i = it.prims.x; i < it.prims.x + it.prims.y; i++) {
    Prim k = prims[i]; float2 d = q - k.a.xy;
    [branch] switch ((int)k.h.x) {
      case 0: outer = max(outer, saturate(1 - outside(d, k.a.zw))); break;
      case 1: outer = max(outer, saturate((stretched(blobs, k, q) - 0.3) / 0.12)); break;
      case 2: inner = max(inner, stretched(atlas, k, q)); break;
      case 3: if (outside(d, k.a.zw) <= 0.5) inner = 1; break;
      case 4: m = max(m, outer); outer = inner = 0; break;
      case 5: m = max(m, min(outer, inner)); outer = inner = 0; break;
      case 6: cut = max(cut, 0.5 - 0.5 * tanh(0.85 * outside(d, k.a.zw) / k.h.y)); break;
      case 7: m *= 1 - cut; cut = 0; break;
      case 8: if (all(d >= 0) && all(d < k.a.zw)) m = 1; break;
      case 9: if (outside(d, k.a.zw) <= 0.5) m = 1; break;
      case 10: m = max(m, stretched(atlas, k, q)); break;
    }
  }
  return m;
}
// Which place of the censor shows at q when it swells or wobbles.
float2 bent(Item it, float2 q) {
  float2 mid = it.rect.xy + it.rect.zw * 0.5, u = (q + 0.5 - mid) / (1 + it.act.z); float l = length(it.warp.xy);
  if (l > 0.05) {
    float2 n = it.warp.xy / l;
    u -= it.warp.xy * (0.75 + 0.25 * sin(dot(u, float2(-n.y, n.x)) / min(it.rect.z, it.rect.w) * 9 + it.warp.z));
  }
  return mid + u - 0.5;
}
bool still(Item it) { return it.act.z == 0 && all(it.warp.xy == 0); }
// The shape as it is, and bent on top of that: nothing is ever less covered for it.
float covered(Item it, float2 q) { float a = shape(it, q); return still(it) || a >= 1 ? a : max(a, shape(it, bent(it, q))); }
float3 cell(Item it, int2 q) { return cells.Load(int3(it.cells.xy + (q - it.grid.xy) / it.grid.z, 0)).rgb; }
float3 between(Texture2D<float4> from, Item it, int2 q) {
  float2 u = clamp((q - it.grid.xy + 0.5) / it.grid.z - 0.5, 0, it.cells.zw - 1), t = frac(u);
  int2 a = it.cells.xy + (int2)u, b = min(a + 1, it.cells.xy + it.cells.zw - 1);
  return lerp(lerp(from.Load(int3(a, 0)).rgb, from.Load(int3(b.x, a.y, 0)).rgb, t.x),
              lerp(from.Load(int3(a.x, b.y, 0)).rgb, from.Load(int3(b, 0)).rgb, t.x), t.y);
}
float3 soft(Item it, int2 q) { return between(smooth, it, q); }
int down(int a, int b) { return (a >= 0 ? a : a - b + 1) / b; }  // a / b rounded down
int2 rest(int2 a, int2 b) { return a - int2(down(a.x, b.x), down(a.y, b.y)) * b; }
bool heart(int2 d, int size, float scale) {
  d.x += (down(d.y, size) & 1) * (size / 2);
  float2 u = (rest(d, int2(size, size)) + 0.5 - size / 2.0) / (size * scale); u.y = 0.125 - u.y;
  float k = dot(u, u) - 1; return k * k * k - u.x * u.x * u.y * u.y * u.y <= 0;
}
static const float3 bright = float3(0.299, 0.587, 0.114);
static const float3 heat[6] = { HEAT };
// how far outside the shapes p is, in pixels, from the blurred masks (as beside a straight edge)
float beyond(float2 at) {
  float v = clamp(spread.SampleLevel(lin, at / screen.xy, 0), 0.001, 0.999);
  return edge.z * 4.91 * (pow(1 - v, 0.14) - pow(v, 0.14));
}
float noise(uint2 p, uint seed) {
  uint n = p.x * 1973u + p.y * 9277u + seed * 26699u; n ^= n >> 15; n *= 0x2c1b3c6du; n ^= n >> 12;
  n *= 0x297a2d39u; n ^= n >> 15; return (n & 255u) / 255.0;
}
float cloud(float2 u, uint seed) {  // smooth noise, 0..1, about 1 from one bump to the next
  int2 k = (int2)floor(u); float2 t = u - k; t = t * t * (3 - 2 * t); uint2 n = (uint2)(k + 65536);
  return lerp(lerp(noise(n, seed), noise(n + uint2(1, 0), seed), t.x),
              lerp(noise(n + uint2(0, 1), seed), noise(n + uint2(1, 1), seed), t.x), t.y);
}
float clouds(float2 u, uint seed) {
  float sum = 0; [loop] for (uint i = 0; i < 3; i++) { sum += cloud(u, seed + i) * (4 >> i); u = u * 2.1 + 7; }
  return sum / 7;
}
// how clear the mouse wiped it at p, 0..1; push: which way it went there
float wiped(float2 p, out float2 push) {
  float out_ = 0; push = 0;
  for (int i = 0; i < TRAIL; i++) {  // each place, and the way there from the one before
    float4 to = trail[i], from = trail[max(i - 1, 0)];
    if (to.z == 0) break;  // (as part of the loop's own condition the compiler gets it wrong)
    if (to.z < 0) from = to;
    if (max(to.w, from.w) <= 0) continue;
    float2 way = to.xy - from.xy, at = p + 0.5 - from.xy; float u = saturate(dot(at, way) / max(dot(way, way), 0.001));
    float far = length(at - u * way) / abs(to.z), w = lerp(from.w, to.w, u);
    out_ = max(out_, w * (1 - smoothstep(0.55, 1, far)));
    push += way * w * (1 - smoothstep(0.3, 2, far));
  }
  return out_;
}
static const uint letters[22] = { LETTERS };
// How a censor comes and goes, over its style's colour c: k is how far along that is. One that comes covers it all.
// whole: how much of the pixel its shape covers.
void act(Item it, float2 q, float whole, inout float3 c, inout float a) {
  float k = it.act.y, short_ = min(it.rect.z, it.rect.w); bool goes = it.act.x < 0; int kind = (int)abs(it.act.x);
  float2 d = q + 0.5 - it.rect.xy, e = d / it.rect.zw; float3 dark = float3(0.05, 0.035, 0.06);
  if (kind == 1) {  // a zip down the middle, its slide on the way down
    float at = (goes ? -0.05 + 1.7 * k : -0.08 + 1.16 * k), side = abs(d.x - it.rect.z * 0.5), tooth = max(3, short_ * 0.028);
    float gap = max(0, goes ? at - e.y : e.y - at) * it.rect.z * (goes ? 0.9 : 0.45);
    bool metal = frac(d.y / (2 * tooth) + (d.x > it.rect.z * 0.5 ? 0.5 : 0)) < 0.5;
    if (goes) { if (side < gap) a = 0; } else if (side < gap) c = dark; else if (gap > 0) c *= 0.62;
    if (side >= gap && side < gap + tooth && (metal || gap == 0)) c = lerp(c, float3(0.86, 0.78, 0.52) * (gap == 0 && !metal ? 0.45 : 1), gap == 0 ? goes ? 1 : 1 - k : 1);
    float2 s = (d - float2(it.rect.z * 0.5, at * it.rect.w)) / tooth;
    if (abs(s.x) < 2.2 && s.y > -1 && s.y < 5) { a = goes ? whole : a; c = float3(0.98, 0.92, 0.7) * (abs(s.x) > 1.4 || s.y < 0.3 ? 1 : 0.7); }
  } else if (kind == 2) {  // slammed down, or off it flies (as large as act.z says)
    if (goes) a *= (1 - k) * (1 - k); else c = lerp(c, 1, 0.65 * pow(saturate(1 - k / 0.7), 2));
  } else if (kind == 3) {  // from the middle outwards, or back into it
    float r = length(e * 2 - 1) / 1.4143, at = goes ? 1 - k : k, glow = saturate(1 - abs(r - at) / 0.05);
    if (r > at) { if (goes) a *= 0; else c = dark; }
    c = lerp(c, float3(1, 0.82, 0.93), glow * 0.8);
  } else if (kind == 4) {  // along a ragged glowing edge
    float n = clouds(q / max(short_ * 0.13, 5), 31) * 1.25 - 0.12, at = -0.1 + 1.2 * k, near = abs(n - at);
    if (goes) { if (n < at) a = 0; c *= saturate((n - at) * 5 + 0.15); } else if (n > at) c = dark * (0.6 + 0.8 * n);
    c += float3(1, 0.42, 0.08) * saturate(1 - near / 0.07) + float3(0.5, 0.45, 0.15) * saturate(1 - near / 0.025);
  }
}
// Pieces that are off: ragged holes with a broken rim and cracks around them.
void chipped(Item it, float2 p, inout float3 c, inout float a) {
  for (int i = 0; i < CHIPS; i++) {
    float4 h = chip[i]; if (h.z <= 0) break;
    float2 u = p + 0.5 - h.xy; float l = length(u); if (l > h.z * 1.9) continue;
    float g = (atan2(u.y, u.x) / 6.28318 + 0.5) * 9, one = floor(g); uint seed = (uint)h.w;
    float r = h.z * lerp(0.62 + 0.38 * noise(uint2((uint)one % 9, 3), seed), 0.62 + 0.38 * noise(uint2(((uint)one + 1) % 9, 3), seed), g - one);
    a *= saturate(l - r);
    if (l < r + max(2, h.z * 0.09)) c = lerp(c, 0.92, 0.7);
    float crack = abs(g - one - 0.5 + 0.25 * sin(l / h.z * 11 + one)) * l * 0.7;
    if (noise(uint2((uint)one, 5), seed) < 0.6 && crack < 1.2 && l < h.z * (1.1 + 0.8 * noise(uint2((uint)one, 7), seed))) c *= 0.35;
  }
}
float4 paint(V v) : SV_Target {
  Item it = items[v.item]; int2 p = (int2)v.pos.xy, q = p - it.prims.zw;
  if (screen.z && exempt.Load(int3(p / 4, 0)) > 0) discard;
  float a = covered(it, q);
  if (edge.w > 0) a = max(a, 1 - smoothstep(0, edge.y, beyond(v.pos.xy)));
  a *= it.c0.a; if (a <= 0) discard;
  float whole = a;
  if (!still(it)) q = clamp((int2)round(bent(it, q)), it.rect.xy, it.rect.xy + it.rect.zw - 1);
  int2 d = q - it.rect.xy;
  int s = it.more.x; float3 c = it.c0.rgb;
  [branch] switch (it.grid.w) {
    case 0: c = cell(it, q); break;
    case 1: c = soft(it, q); break;
    case 2: c = saturate(soft(it, q) * 0.35 + 140.75 / 255) + grain.Load(int3((d + (int2)it.f.zw) % 1024, 0)); break;
    case 4: c = noise(d * it.more.zw / it.rect.zw, (uint)it.f.y); break;
    case 5: if (down(d.x + d.y, s) & 1) c = it.c1.rgb; break;
    case 6: if ((down(d.x, s) + down(d.y, s)) & 1) c = it.c1.rgb; break;
    case 7: c = soft(it, q) * 0.45 + 0.55 * 228 / 255; a *= 1 - it.f.x * 0.65; break;
    case 8: c = cell(it, q); a *= 1 - it.f.x; break;
    case 9: if (rest(d, s).y < it.more.y) a = 0; break;
    case 10: if (all(rest(d, s) < it.more.y)) a = 0; break;
    case 11: {
      float4 i = picture.Load(int3(d, 0)); if (all(it.act == 0) && it.warp.w == 0) return i * a;
      c = i.rgb / max(i.a, 0.004); a *= i.a; break;
    }
    case 12: {  // the middle of the hexagon it's in: of two square lattices' points, the nearer
      int2 per = int2(s, 2 * it.more.y), u = rest(d + it.more.zw, per);
      int2 m = (u + per / 2) / per * per - u, n = per / 2 - u;
      c = between(cells, it, q + (dot(m, m) <= dot(n, n) ? m : n)); break;
    }
    case 13: {
      c = cell(it, q); float2 k = (q - it.grid.xy) % it.grid.z + 0.5 - it.grid.z / 2.0;
      c *= 0.25 + 0.75 * saturate(it.grid.z * (0.25 + 0.28 * dot(c, bright)) + 0.5 - length(k)); break;
    }
    case 14: { float k = saturate(dot(soft(it, q), bright)) * 5; int i = min((int)k, 4); c = lerp(heat[i], heat[i + 1], k - i); break; }
    case 15: {
      uint band = down(d.y, s), tick = it.more.y; int jump = 0, pull = 0;
      if (noise(uint2(band, 1), tick) < 0.35) { jump = round((noise(uint2(band, 2), tick) - 0.5) * 6); pull = 1; }
      int2 k = (q - it.grid.xy) / it.grid.z; int3 x = clamp(k.x + jump + int3(-pull, 0, pull), 0, it.cells.z - 1);
      c = float3(cells.Load(int3(it.cells.xy + int2(x.r, k.y), 0)).r, cells.Load(int3(it.cells.xy + int2(x.g, k.y), 0)).g,
                 cells.Load(int3(it.cells.xy + int2(x.b, k.y), 0)).b) * (d.y % 4 == 0 ? 0.8 : 1); break;
    }
    case 16: if (heart(d, s, it.f.x)) a = 0; break;
    case 17: if (heart(d, s, it.f.x)) c = it.c1.rgb; break;
    case 18: c = cell(it, q); a *= 1 - it.c1.a * (1 - smoothstep(0.7, 1, length(p + 0.5 - it.c1.xy) / it.c1.z)); break;
    case 19: c = soft(it, q); a *= 1 - it.f.x; break;
    case 20: {  // tiles: f.x how many open, f.y the time in turns; more: size, the first one's number
      int2 at = q - it.grid.xy, k = at / s; uint2 id = (uint2)(k + it.more.yz + 4096);
      float u = it.f.y + noise(id, 7), dx = abs((at.x - k.x * s + 0.5) / s - 0.5) * 2;
      float gap = noise(id, 11 + (uint)u) < it.f.x ? sin(3.14159 * frac(u)) : 0;
      if (dx < gap) a = 0;
      c = cell(it, q) * (gap > 0 ? 0.55 + 0.45 * saturate((dx - gap) / max(1 - gap, 0.05)) : 1); break;
    }
    case 21: {  // searchlight: f.y where the strip is along its way, f.z how wide, f.x how clear
      float k = abs(dot(d + 0.5, float2(0.906, 0.423)) - it.f.y) / it.f.z, on = 1 - smoothstep(0.75, 1, k);
      c = lerp(cell(it, q), 1, 0.5 * saturate(1 - abs(k - 1) * 4)); a *= 1 - it.f.x * on; break;
    }
    case 22: {  // tide: clear outside f.x (share of the way from the middle to the edge); f.y seconds
      float2 u = (d + 0.5) / it.rect.zw * 2 - 1, v = u * u; v *= v; v *= v;  // (nearly the box's own shape, so
      float r = pow(v.x + v.y, 0.125), g = atan2(u.y, u.x);                  // its corners aren't open all the time)
      float at = it.f.x + (1 - it.f.x) * 0.35 * (0.6 * sin(5 * g + it.f.y * 1.7) + 0.4 * sin(9 * g - it.f.y * 1.1));
      c = lerp(cell(it, q), 1, 0.45 * saturate(1 - abs(r - at) / 0.05) * step(it.f.x, 0.995));
      a *= 1 - smoothstep(at, at + 0.04, r) * step(it.f.x, 0.995); break;
    }
    case 23: { float2 push; c = soft(it, q) * 0.4 + 0.6 * 232 / 255; a *= 1 - it.f.x * wiped(p, push); break; }  // steam
    case 24: {  // puzzle: pieces of s cells, each showing one near it; f.y the time in turns
      int2 k = (q - it.grid.xy) / it.grid.z + it.more.yz, m = int2(down(k.x, s), down(k.y, s)), u2 = k - m * s;
      uint2 id = (uint2)(m + 4096);
      float u = it.f.y + noise(id, 3); uint turn = (uint)u;
      int2 off = int2(noise(id, 5 + turn) * 4.99, noise(id, 105 + turn) * 4.99) - 2;
      if (all(off == 0)) off = int2(1, -1);
      int2 from = k + off * s - it.more.yz, other = k - off * s - it.more.yz;  // beside the area: the other way
      if (from.x < 0 || from.x >= it.cells.z) from.x = other.x;
      if (from.y < 0 || from.y >= it.cells.w) from.y = other.y;
      c = any(from < 0) || any(from >= it.cells.zw) ? 0.25 : cells.Load(int3(it.cells.xy + from, 0)).rgb;
      int2 rim = min(u2, s - 1 - u2); if (min(rim.x, rim.y) == 0) c *= 0.55;
      c *= smoothstep(0, 0.12, min(frac(u), 1 - frac(u))) * 0.7 + 0.3; break;
    }
    case 25: {  // ascii: a letter for every cell (effects.LETTERS)
      int2 at = q - it.grid.xy, k = at / it.grid.z, u = (at - k * it.grid.z) * 6 / it.grid.z; c = cell(it, q);
      uint which = 2 * (uint)round(saturate(dot(c, bright)) * 10) + (noise((uint2)(k + it.more.yz + 4096), 13) < 0.5);
      bool ink = all(u < 5) && (letters[which] >> (u.x + 5 * u.y)) & 1; c = ink ? c * 1.3 + 0.086 : c * 0.2; break;
    }
    case 26: {  // oil: the strokes of the cells around it, the topmost one that reaches it
      int2 at = q - it.grid.xy, k = at / it.grid.z; float top = -1, s1 = it.grid.z; c = cell(it, q);
      for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
        int2 m = clamp(k + int2(x, y), 0, it.cells.zw - 1); uint2 id = (uint2)(k + int2(x, y) + it.more.yz + 4096);
        float order = noise(id, 23); if (order <= top) continue;
        int2 lo = max(m - 1, 0) + it.cells.xy, hi = min(m + 1, it.cells.zw - 1) + it.cells.xy, here = m + it.cells.xy;
        float2 slope = float2(dot(smooth.Load(int3(hi.x, here.y, 0)).rgb - smooth.Load(int3(lo.x, here.y, 0)).rgb, bright),
                              dot(smooth.Load(int3(here.x, hi.y, 0)).rgb - smooth.Load(int3(here.x, lo.y, 0)).rgb, bright));
        float kind = noise(id, 24), turn = dot(slope, slope) > 0.0001 ? atan2(slope.x, -slope.y) : (kind - 0.5) * 2.4;
        float2 u = at + 0.5 - (k + int2(x, y) + 0.5 + (float2(noise(id, 21), noise(id, 22)) - 0.5) * 0.5) * s1;
        float along = dot(u, float2(cos(turn), sin(turn))) / s1, side = dot(u, float2(-sin(turn), cos(turn))) / s1;
        float r = length(float2(max(abs(along) - 0.7, 0), side));
        if (r > 0.52 - 0.05 * noise((uint2)(int2(side * 16 + 32, 0)), id.x)) continue;
        top = order; float hair = cloud(float2(side * 14 + 40, along * 1.5 + 9), id.x + id.y * 7);
        c = cells.Load(int3(here, 0)).rgb * (0.92 + 0.16 * kind) * (0.86 + 0.24 * hair) + 0.10 * smoothstep(0.30, 0.46, -side) - 0.05 * smoothstep(0.34, 0.5, side);
      }
      break;
    }
    case 27: {  // curtain: f.x how far it's open (a share of its width), f.y seconds, f.z how wide a fold is
      float half_ = it.rect.z * 0.5, y = d.y / (float)it.rect.w, gap = it.f.x * half_ * (0.94 + 0.06 * sin(y * 9 + it.f.y * 1.3));
      float x = d.x + 0.5 - half_, side = abs(x) - gap; if (side < 0) a = 0;
      float g = 6.28318 * (side / max(1 - gap / half_, 0.05) / it.f.z + 0.3 * y * sin(it.f.y * 0.9 + y * 3 + sign(x)));
      float s1 = 0.5 + 0.5 * cos(g + 0.7 * sin(g * 0.37)); c *= 0.22 + 0.85 * s1 + 0.35 * pow(s1, 8);
      if (gap > 1) c = lerp(c, float3(0.85, 0.66, 0.25) * (0.6 + 0.4 * sin(d.y * 1.3)), saturate(1 - side / 3)); break;
    }
    case 28: {  // smoke: f.x how clear where it's wiped, f.y seconds, f.z how large a puff is
      float2 push; float w = wiped(p, push); float2 u = (d - push * 1.6) / it.f.z, drift = float2(0.11, -0.16) * it.f.y;
      float2 curl = float2(clouds(u * 0.7 + drift, 41), clouds(u * 0.7 - drift.yx + 5, 44)) - 0.5;
      float n = clouds(u + curl * 2.4 + drift * 1.7, 47);
      c = soft(it, q) * 0.22 + 0.78 * lerp(float3(0.20, 0.20, 0.23), float3(0.86, 0.86, 0.89), smoothstep(0.22, 0.78, n));
      a *= 1 - it.f.x * w * saturate(0.45 + 1.5 * w - 0.9 * n); break;
    }
    case 29: {  // shatter: s how large a shard is; each shows the picture from beside it, turned a little; f.y seconds
      float2 u = (q + 0.5 - it.grid.xy) / s + it.more.yz * it.grid.z / (float)s; int2 k = (int2)floor(u), mine = 0;
      float d1 = 9, d2 = 9; float2 middle = 0;
      for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
        uint2 id = (uint2)(k + int2(x, y) + 4096); float2 m = k + int2(x, y) + 0.5 + (float2(noise(id, 51), noise(id, 52)) - 0.5) * 0.86;
        float l = length(u - m); if (l < d1) { d2 = d1; d1 = l; mine = k + int2(x, y); middle = m; } else d2 = min(d2, l);
      }
      uint2 id = (uint2)(mine + 4096); float g = noise(id, 53) * 6.28318, turn = (noise(id, 54) - 0.5) * 0.5 + 0.03 * sin(it.f.y * 0.8 + g);
      float2 rel = (u - middle) * s, off = float2(cos(g), sin(g)) * s * (0.62 + 0.4 * noise(id, 55) + 0.03 * sin(it.f.y * 0.6 + g * 3));
      float2 spun = float2(rel.x * cos(turn) - rel.y * sin(turn), rel.x * sin(turn) + rel.y * cos(turn)) - rel;
      float2 lo = it.rect.xy, hi = it.rect.xy + it.rect.zw - 1, from = q + spun + off, other = q + spun - off;  // beside it: the other way
      if (from.x < lo.x || from.x > hi.x) from.x = other.x;
      if (from.y < lo.y || from.y > hi.y) from.y = other.y;
      c = any(from < lo) || any(from > hi) ? 0.25 : cell(it, (int2)from); c = c * (0.78 + 0.34 * noise(id, 56)) + 0.05 * noise(id, 57);
      float rim = (d2 - d1) * s, shine = saturate(1 - abs(frac(dot(d, float2(0.7, 0.4)) / (it.rect.z + it.rect.w) - it.f.y * 0.11 + noise(id, 58) * 0.12) - 0.5) * 14);
      c += shine * 0.10; c = lerp(c, 0.95, 0.85 * saturate(1.7 - rim * 0.6)); c *= rim > 3 && rim < 5 ? 0.75 : 1; break;
    }
    case 30: {  // hologram: s from one scan line to the next, f.x how clear between them, f.y seconds
      int band = (int)(d.y / 9 + it.f.y * 7); int jump = noise(uint2(band + 9, 1), (uint)(it.f.y * 9)) < 0.035 ? 3 : 0;
      int2 k = clamp((q - it.grid.xy) / it.grid.z + int2(jump, 0), 0, it.cells.zw - 1);
      float l = dot(cells.Load(int3(it.cells.xy + k, 0)).rgb, bright), lines = 0.5 + 0.5 * sin((d.y + it.f.y * 16) * 6.28318 / s);
      float beam = saturate(1 - abs(frac(d.y / (float)it.rect.w * 0.8 - it.f.y * 0.22) - 0.5) * 9), shaky = 0.9 + 0.1 * noise(uint2(7, 7), (uint)(it.f.y * 24));
      c = float3(0.16, 0.82, 1) * (0.10 + 1.0 * l) * (0.55 + 0.45 * (1 - lines)) * shaky + float3(0.1, 0.35, 0.42) * beam;
      a *= 1 - it.f.x * lines * (1 - 0.6 * beam) * (jump ? 0.3 : 1) * shaky; break;
    }
  }
  c = c * (1 + 0.45 * it.warp.w) + 0.07 * it.warp.w;
  if (it.act.x != 0) act(it, q, whole, c, a);
  if (it.act.w > 0) chipped(it, p, c, a);
  return float4(saturate(c) * a, a);
}
float mask(V v) : SV_Target {
  Item it = items[v.item];
  return covered(it, (int2)(v.pos.xy * 2) - it.prims.zw) * it.c0.a * (it.act.x < 0 ? 1 - it.act.y : 1);
}
float4 around(uint v : SV_VertexID) : SV_Position {
  float2 p = area.xy + area.zw * float2(v & 1, v >> 1);
  return float4(p.x / screen.x * 2 - 1, 1 - p.y / screen.y * 2, 0, 1);
}
float4 rim(float4 at : SV_Position) : SV_Target {
  if (screen.z && exempt.Load(int3((int2)at.xy / 4, 0)) > 0) discard;
  float a = edge.x == 2 ? saturate(edge.y + 0.5 - beyond(at.xy))
                        : 0.95 * pow(saturate(2 * spread.SampleLevel(lin, at.xy / screen.xy, 0)), 1.4);
  a *= ink.a * saturate((1 - masks.SampleLevel(lin, at.xy / screen.xy, 0)) * 4);  // not inside a censor
  if (a <= 0.004) discard;
  return float4(ink.rgb * a, a);
}"""
_SHAPES = _SHAPES.replace("TRAIL", str(_TRAIL)).replace("CHIPS", str(lively.CHIPS)).replace(
    "LETTERS", ", ".join(str(bits) for pair in effects.LETTERS for bits in pair)).replace("HEAT", ", ".join("float3({}, {}, {}) / 255".format(*c) for c in effects.HEAT))


def lead_s(hz: float, shape: str = "rounded") -> float:
    """How far ahead of the picture a moving area reaches: until the drawing shows, on a monitor that
    redraws hz times a second (measured at 60, 144 and 240). An exact outline has no spare edge, so
    it reaches further: at 900-1500 px/s its worst moments then cover 85-87% instead of 76-83%."""
    if LEAD_S is not None:
        return LEAD_S
    return max(0.0055 + 1.67 / hz, 0.04 if shape == "exact" else 0.0)


def edge_of(look: dict) -> tuple | None:
    """(which of config.EDGES, its width, how far its masks are blurred, how far it reaches), px."""
    kind, width = look.get("edge", "none"), float(look.get("edge_width", 6))
    if kind == "line":
        return 2, width, max(2.0, width / 2), int(width) + 2
    if kind in ("glow", "beat"):
        return 3, width, max(2.0, 1.5 * width), int(4 * width) + 2
    return (1, width, max(2.0, width / 2), int(width) + 2) if kind == "soft" else None


class Item(NamedTuple):
    """One censored area. Its rect, layers and grid are where its picture was at `when` (show());
    speed (px/s) says how to move them on for a newer one."""
    rect: tuple
    layers: list                 # shapes.layers
    look: dict                   # the [overlay] settings to draw it with
    grid: tuple = (0.0, 0.0)     # where the mosaic starts (RegionHold.grid)
    speed: tuple = (0.0, 0.0)
    image: np.ndarray | None = None  # drawn instead of a style: (h, w, 4) uint8, premultiplied B, G, R, A
    words: bool = False          # words_on: they lie on a censor, but aren't one


@functools.lru_cache(maxsize=32)
def _label(w: int, h: int, color: str, text: str) -> np.ndarray:
    bgr = effects.apply(np.zeros((h, w, 3), np.uint8), (0, 0, w, h),
                        {"style": "label", "color": color, "label_text": text})
    return np.dstack([bgr, np.full((h, w), 255, np.uint8)])


@functools.lru_cache(maxsize=64)
def _words(text: str, width: int) -> np.ndarray:
    """White letters with a dark edge, about `width` px wide (premultiplied B, G, R, A)."""
    import cv2
    font = cv2.FONT_HERSHEY_DUPLEX
    (tw, th), base = cv2.getTextSize(text, font, 1.0, 2)
    scale = width / (tw + 8)
    thick = max(1, round(scale * 2))
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    rim = thick + max(2, round(scale * 3))
    ink = np.zeros((th + base + 2 * rim, tw + 2 * rim), np.uint8)
    dark = ink.copy()
    cv2.putText(ink, text, (rim, rim + th), font, scale, 255, thick, cv2.LINE_AA)
    cv2.putText(dark, text, (rim, rim + th), font, scale, 255, thick + rim, cv2.LINE_AA)
    return np.dstack([ink, ink, ink, cv2.max(ink, dark)])


def words_on(rect: tuple, look: dict, text: str, speed: tuple = (0.0, 0.0)) -> Item | None:
    """The words across the middle of a censored area, or None if it's too small for them. Their size
    goes in steps, so they hold still while the area breathes."""
    x, y, w, h = rect
    width = min(int(w * 0.8), int(h * 0.12 * (len(text) + 4)), 900)
    if width < max(56, 9 * len(text)):
        return None
    image = _words(text, width // 24 * 24)
    ih, iw = image.shape[:2]
    at = (x + (w - iw) // 2, y + (h - ih) // 2, iw, ih)
    return Item(at, [(shapes.BOX, at, None)], look, speed=speed, image=image, words=True)


class _Peek:
    """The peek style's window: opens where the mouse points at a censor, closes when it stays there
    too long, and only opens again once the mouse has been away a moment."""
    OPEN_S, STARE_S, SHUT_S, AWAY_S = 0.25, 2.5, 0.4, 1.0

    def __init__(self):
        self.open = 0.0
        self.last = self.away = -1e9
        self.since: float | None = None

    def update(self, t: float, on: bool) -> float:
        """on: the mouse is on a censor. Returns how far it's open, 0..1."""
        dt, self.last = min(0.1, max(0.0, t - self.last)), t
        if not on:
            self.away = self.away if self.since is None else t
            self.since = None
        elif self.since is None and t - self.away >= self.AWAY_S:
            self.since = t
        want = self.since is not None and t - self.since < self.STARE_S
        self.open = min(1.0, self.open + dt / self.OPEN_S) if want else max(0.0, self.open - dt / self.SHUT_S)
        return self.open


class _Steam:
    """The steam style's wiped trail: strokes where the mouse went over it, clear at first and fogging over in FADE_S.
    Rub for RUB_S and it stays shut for SHUT_S. The mouse is only seen once a drawing, so a stroke is the way from each
    place to the next, not the places themselves: those are far apart when it's quick."""
    FADE_S, RUB_S, SHUT_S = 2.6, 4.0, 3.0
    EVERY, OFTEN_S = 0.35, 0.015  # a new place after this share of its width, and this long (_TRAIL x that is FADE_S)
    JUMP = 25000.0                # px/s: faster than a hand, so it was put there (a touch, a program): no stroke
    GRID = 48                     # how finely it's worked out how much is open

    def __init__(self):
        self.places: collections.deque = collections.deque(maxlen=_TRAIL)  # (x, y, width, when, it goes on from the last)
        self.last, self.rubbed, self.shut = -1e9, 0.0, -1e9
        self.at, self.on, self.moved = None, False, -1e9  # the mouse at the last drawing, and when it last moved
        self._there: list = []  # [(item, where on its grid it is)]: the last few, as long as they stay the same

    def update(self, t: float, at: tuple, width: float, on: bool, items: list = (), most: float = 1.0) -> bytes:
        """at: the mouse; on: it's on a censor. The trail, as the shader takes it. items: the censors it's on, which
        are never wiped for more than `most` of what they cover: past that all of it gets mistier."""
        gap = max(0.0, t - self.last)
        dt, self.last = min(0.1, gap), t
        was, was_on, self.on = self.at, self.on, on
        far = 0.0 if was is None else ((at[0] - was[0]) ** 2 + (at[1] - was[1]) ** 2) ** 0.5
        if was is None or far >= 2:  # (a hand that rests on it trembles)
            self.at = at
            self.moved = t if was is not None else self.moved
        rubbing = on and t >= self.shut and t - self.moved < 0.15
        self.rubbed = self.rubbed + dt if rubbing else max(0.0, self.rubbed - dt / 2)
        if self.rubbed > self.RUB_S:
            self.rubbed, self.shut = 0.0, t + self.SHUT_S
        if (on or was_on) and self.moved == t and t >= self.shut:  # (was_on: the stroke goes on to the edge)
            self._wipe(t, at, width, was if gap < 0.25 and far < self.JUMP * max(gap, 0.008) else None, was_on)
        while len(self.places) > 1 and t - self.places[1][3] > self.FADE_S:
            self.places.popleft()
        if self.shut - 0.9 * self.SHUT_S <= t < self.shut:
            self.places.clear()  # it's shut now: the next stroke is a new one
        out = np.zeros((_TRAIL, 4), np.float32)
        if not self.places:
            return out.tobytes()
        x, y, r, when, goes_on = np.array(self.places, np.float64).T
        clear = 1 - (t - when) / self.FADE_S
        if t < self.shut:  # shutting: what's open goes in the first tenth
            clear = np.minimum(clear, 10 * (self.shut - t) / self.SHUT_S - 9)
        n = len(x)
        out[:n] = np.stack([x + 0.5, y + 0.5, np.where(goes_on > 0, r, -r), np.clip(1.6 * clear, 0, 1)], 1)
        out[0, 2] = -abs(out[0, 2])
        if most < 1 and out[:n, 3].any():
            out[:n, 3] *= min([1.0, *(most / max(1e-6, self._open(out[:n], i)) for i in items)])
        return out.tobytes()

    def _wipe(self, t: float, at: tuple, width: float, was: tuple | None, was_on: bool) -> None:
        """was: where the stroke comes from; None: it starts here."""
        if was is None or not was_on or not self.places:
            self.places.append((*(at if was is None else was), width, t, False))
            if was is None:
                return
        elif len(self.places) > 1 and self.places[-1][4]:  # the last place moves along until it's far enough
            a, b = self.places[-2], self.places[-1]
            if b[3] - a[3] < self.OFTEN_S or (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 < (self.EVERY * width) ** 2:
                self.places.pop()
        self.places.append((*at, width, t, True))

    def _open(self, trail: np.ndarray, item: "Item") -> float:
        """How much of what this item covers is wiped, 0..1."""
        import cv2
        x, y, w, h = item.rect
        f = self.GRID / max(w, h)
        nx, ny = max(1, round(w * f)), max(1, round(h * f))
        there = next((m for i, m in self._there if i is item), None)
        if there is None:
            there = covers(item, *np.meshgrid(x + (np.arange(nx) + 0.5) / f, y + (np.arange(ny) + 0.5) / f))
            self._there = [*self._there, (item, there)][-8:]
        wiped = np.zeros((ny, nx), np.float32)
        at = np.round((np.clip(trail[:, :2], (x - 4 * w, y - 4 * h), (x + 5 * w, y + 5 * h)) - (x, y)) * f * 16 - 8).astype(int).tolist()
        for k, (r, clear) in enumerate(trail[:, 2:].tolist()):  # (the later ones are clearer: they go on top)
            if clear > 0:
                cv2.line(wiped, at[k] if r < 0 else at[k - 1], at[k], clear, max(1, round(1.7 * abs(r) * f)), cv2.LINE_8, 4)
        return float(wiped[there].sum()) / max(1, np.count_nonzero(there))


class _Shy:
    """The shy style: how far it has covered up, 0..1. Quickly when the mouse comes near, and slowly
    open again."""
    SHUT_S, OPEN_S = 0.12, 3.0

    def __init__(self):
        self.shut, self.last = 0.0, -1e9

    def update(self, t: float, near: float) -> float:
        """near: 0 (the mouse is far away) .. 1 (on it)."""
        dt, self.last = min(0.1, max(0.0, t - self.last)), t
        self.shut = min(near, self.shut + dt / self.SHUT_S) if near > self.shut else max(near, self.shut - dt / self.OPEN_S)
        return self.shut


def _mouse() -> tuple[int, int]:
    p = (ctypes.c_long * 2)()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p[0], p[1]


_BLUR_AT = [(dx, dy, np.exp(-(dx * dx + dy * dy) / 2)) for dx in np.arange(-1.5, 2, 0.75) for dy in np.arange(-1.5, 2, 0.75)]
_BLUR_AT = [(dx, dy, k / sum(k for *_, k in _BLUR_AT)) for dx, dy, k in _BLUR_AT]


def covers(item: "Item", x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """At which of these places (px) the item's censor is: the shader's shape(), yes or no."""
    outer = inner = cut = on = np.zeros(np.shape(x), bool)

    def oval(a, dx=0.0, dy=0.0, more=0.0):
        return ((x + dx - a[0]) / max(a[2] + more, 1e-3)) ** 2 + ((y + dy - a[1]) / max(a[3] + more, 1e-3)) ** 2 <= 1

    def melted(p, ovals):  # (_MELT: a blur of them, looked at in 5 x 5 places)
        got, far = np.zeros(np.shape(x)), p.sigma * p.f
        for dx, dy, k in _BLUR_AT:
            got += k * functools.reduce(np.logical_or, (oval(a, dx * far, dy * far, p.grow) for a in ovals))
        return got > 0.36

    def box(a):
        return (x >= a[0]) & (x < a[0] + a[2]) & (y >= a[1]) & (y < a[1] + a[3])

    def mask(a, m):
        there = box(a)
        got = there.copy()
        got[there] = m[((y[there] - a[1]) * m.shape[0] / a[3]).astype(int), ((x[there] - a[0]) * m.shape[1] / a[2]).astype(int)] > 127
        return got

    for n, (op, a, p) in enumerate(item.layers):
        if op == shapes.ELLIPSE:
            outer = outer | oval(a)
        elif op == shapes.BLOB:
            outer = outer | melted(p, [b for o, b, _ in item.layers[n - p.back:n] if o == shapes.ELLIPSE])
        elif op == shapes.OUTLINE:
            inner = inner | mask(a, p)
        elif op == shapes.OVAL:
            inner = inner | oval(a)
        elif op in (shapes.PART, shapes.CUT):
            on = on | (outer if op == shapes.PART else outer & inner)
            outer = inner = np.zeros_like(on)
        elif op == shapes.CLEAR:
            cut = cut | oval(a)
        elif op == shapes.CARVE:
            on, cut = on & ~cut, np.zeros_like(on)
        elif op in (shapes.BOX, shapes.CORE, shapes.MASK):
            on = on | (box(a) if op == shapes.BOX else oval(a) if op == shapes.CORE else mask(a, p))
    return on


_AROUND = np.array([(0, 0), *((x, y) for x in (-4, 0, 4) for y in (-4, 0, 4) if x or y)], float).T


def touches(item: "Item", x: float, y: float) -> bool:
    """Whether the mouse at (x, y) is on the item's censor itself, or within 4 px of it."""
    left, top, w, h = item.rect
    return (left - 4 <= x < left + w + 4 and top - 4 <= y < top + h + 4
            and bool(covers(item, x + _AROUND[0], y + _AROUND[1]).any()))


def _rgb(bgr) -> tuple:
    return bgr[2] / 255, bgr[1] / 255, bgr[0] / 255, 1.0


def recipe(item: Item) -> dict:
    """How the shaders draw this item's style: effects.apply's numbers."""
    x, y, w, h = item.rect
    o, short = item.look, min(w, h)
    style, intensity = o.get("style", "pixelate"), o.get("intensity", "medium")
    block = effects._block(w, h, intensity, o.get("strength", 16))
    color = color_bgr(o.get("color", "black"))
    visible = TEASE_VISIBLE.get(intensity, 0.45)
    if item.image is not None:
        return {"do": IMAGE, "image": item.image}
    if style == "label":
        text = effects.caption_line(o, time.monotonic()) or o.get("label_text") or "CENSORED"
        return {"do": IMAGE, "image": _label(w, h, o.get("color", "black"), text)}
    if style in ("black", "white", "solid"):
        return {"do": FLAT, "c0": _rgb({"black": (0, 0, 0), "white": (255, 255, 255)}.get(style, color))}
    if style == "blur":
        return {"do": SMOOTH, "block": block}
    if style == "frosted":
        return {"do": FROSTED, "block": effects._step(max(2, block // 2))}
    if style == "static":
        size = max(2, block // 3)
        return {"do": STATIC, "more": (0, 0, max(1, w // size), max(1, h // size))}
    if style == "stripes":
        other = (0, 0, 0) if sum(color) > 100 else (0, 210, 250)
        return {"do": STRIPES, "c0": _rgb(color), "c1": _rgb(other), "more": (max(6, block), 0, 0, 0)}
    if style == "checker":
        other = (255, 255, 255) if sum(color) < 384 else (40, 40, 40)
        return {"do": CHECKER, "c0": _rgb(color), "c1": _rgb(other), "more": (max(6, block), 0, 0, 0)}
    if style == "veil":
        return {"do": VEIL, "block": effects._step(max(3, int(short * 0.05))), "visible": visible}
    if style in ("pulse", "heartbeat"):
        return {"do": PULSE, "block": effects._step(max(4, int(short * 0.12))), "visible": visible, "pulse": style,
                "rate": ANIMATED_FPS if o.get("pulse_level") is None else 0}
    if style == "peek":
        return {"do": PEEK, "block": block, "peek": (max(24, short * (0.12 + 0.3 * visible)), min(0.95, visible + 0.25)),
                "rate": ANIMATED_FPS}
    if style in ("almost", "shy"):
        return {"do": CLEARING, "block": effects._step(max(4, int(short * 0.09))), "visible": visible, "moves": style,
                "rate": ANIMATED_FPS if style == "shy" or o.get("pulse_level") is None else 0}
    if style == "tiles":
        size = max(8, int(short * 0.09))
        return {"do": TILES, "block": size, "visible": 0.8 * visible, "more": (size, 0, 0, 0), "numbered": 1,
                "moves": style, "rate": ANIMATED_FPS}
    if style == "searchlight":
        return {"do": SEARCHLIGHT, "block": block, "visible": min(0.95, visible + 0.3), "moves": style,
                "wide": max(6, short * (0.05 + 0.2 * visible)), "rate": ANIMATED_FPS}
    if style == "tide":
        return {"do": TIDE, "block": block, "shows": visible, "moves": style, "rate": ANIMATED_FPS}
    if style == "steam":
        return {"do": STEAM, "block": effects._step(max(3, int(short * 0.05))), "visible": min(0.95, visible + 0.25), "limit": visible,
                "moves": style, "wide": max(14, short * (0.03 + 0.17 * visible)), "rate": ANIMATED_FPS}
    if style == "puzzle":
        size = max(2, int(short * (0.045 - 0.04 * visible)))
        return {"do": PUZZLE, "block": size, "more": (max(4, round(short / 6 / size)), 0, 0, 0), "numbered": 1,
                "moves": style, "rate": ANIMATED_FPS}
    if style == "ascii":
        return {"do": ASCII, "block": effects.ascii_size(block), "numbered": 1}
    if style == "oil":
        return {"do": OIL, "block": effects.oil_size(block), "numbered": 1}
    if style == "curtain":
        return {"do": CURTAIN, "c0": (*(v / 255 for v in effects.VELVET), 1.0), "moves": style, "shows": visible,
                "wide": effects.curtain_fold(short), "rate": ANIMATED_FPS if o.get("opens") else CALM_FPS}
    if style == "smoke":
        return {"do": SMOKE, "block": effects._step(max(3, int(short * 0.05))), "visible": min(0.95, visible + 0.25), "limit": visible,
                "moves": style, "wide": max(14, short * (0.03 + 0.17 * visible)), "puff": max(24.0, short * 0.22), "rate": ANIMATED_FPS}
    if style == "shatter":
        return {"do": SHATTER, "block": max(2, int(short * (0.06 - 0.06 * visible))), "more": (max(16, int(short * 0.24)), 0, 0, 0),
                "numbered": 1, "moves": style, "rate": CALM_FPS}
    if style == "hologram":
        return {"do": HOLOGRAM, "block": effects._step(max(3, int(short * 0.04))), "visible": min(0.95, 1.6 * visible),
                "more": (max(4, int(short * 0.03)), 0, 0, 0), "moves": style, "rate": CALM_FPS * 2}
    if style in ("lace", "hearts"):
        return {"do": LACE if style == "lace" else HEARTS, "c0": _rgb(color), "c1": _rgb(effects.hearts_color(color)),
                "visible": effects.heart_scale(style, visible), "more": (effects.heart_size(style, short, block), 0, 0, 0)}
    if style == "hexagons":
        s, r = effects.hex_size(block)
        gx, gy = (int(round(v)) for v in item.grid)
        return {"do": HEXAGONS, "block": block, "more": (s, r, (x - gx) % s, (y - gy) % (2 * r))}
    if style == "dots":
        return {"do": DOTS, "block": max(4, block)}
    if style == "thermal":
        return {"do": THERMAL, "block": block}
    if style == "glitch":
        return {"do": GLITCH, "block": block, "more": (max(3, block // 2), 0, 0, 0), "rate": effects.GLITCH_FPS}
    if style == "blinds":
        period = max(6, int(short * 0.045))
        return {"do": BLINDS, "c0": _rgb(color), "more": (period, max(1, round(period * visible * 0.5)), 0, 0)}
    if style == "mesh":
        period = max(8, int(short * 0.06))
        return {"do": MESH, "c0": _rgb(color), "more": (period, max(1, round(period * visible ** 0.5)), 0, 0)}
    return {"do": NEAREST, "block": block}


class _Scene:
    """Items ready for the card: their records and layers as the shaders read them."""

    def __init__(self, items: list, atlas: "_Atlas"):
        if len(items) > _ITEMS:
            raise OSError(f"{len(items)} areas at once")
        self.items = items
        self.edge = edge_of(items[0].look) if items else None  # the same for all of them
        pad = self.edge[3] if self.edge and self.edge[0] == 1 else 0  # soft: the style reaches out into it
        self.recipes = [recipe(i) for i in items]
        self.records = np.zeros((len(items), 40), np.int32)
        self.floats = self.records.view(np.float32)
        rows: list = []
        self.melts: list = []  # what _MELT has to work out
        bx = by = high = 0     # the next one's place among them
        places = atlas.places([p for i in items for _, _, p in i.layers if isinstance(p, np.ndarray)])
        for n, (item, r) in enumerate(zip(items, self.recipes)):
            rec, flt = self.records[n], self.floats[n]
            x, y, w, h = item.rect
            rec[0:4] = item.rect
            rec[7] = r["do"]
            block = r.get("block")
            if block:
                gx, gy = int(round(item.grid[0])) % block, int(round(item.grid[1])) % block
                gx0, gy0 = (x - pad - gx) // block * block + gx, (y - pad - gy) // block * block + gy
                rec[4:7] = gx0, gy0, block
                rec[10:12] = -((gx0 - x - pad - w) // block), -((gy0 - y - pad - h) // block)
            rec[12:14] = len(rows), len(item.layers)
            flt[16:20], flt[20:24] = r.get("c0", (0, 0, 0, 1)), r.get("c1", (0, 0, 0, 1))
            flt[24] = r.get("visible", 0.0)
            rec[28:32] = r.get("more", (0, 0, 0, 0))
            if "numbered" in r:  # cells by place in the picture: a tile stays the same one when the area grows
                rec[29:31] = [(at - int(round(g))) // block for at, g in zip((gx0, gy0), item.grid)]
            for op, a, p in item.layers:
                if isinstance(p, shapes.Blob):
                    reach = int(3 * p.sigma) + 1
                    if bx + p.w > _BLOBS[0]:
                        bx, by, high = 0, by + high, 0
                    if p.w > _BLOBS[0] or by + p.h + 2 * reach > _BLOBS[1]:
                        rows.append((shapes.PART, 0, 0, 0, *a, 0, 0, 0, 0))  # no room: the ellipses alone cover it all
                        continue
                    self.melts.append((struct.pack("8i4f", bx, by, p.w, p.h, len(rows) - p.back, len(rows), p.f, reach,
                                                   a[0], a[1], p.sigma, p.grow), p.w, p.h, reach))
                    rows.append((op, 0, p.f, p.f, *a, bx, by, p.w, p.h))
                    bx, high = bx + p.w, max(high, p.h + 2 * reach)
                elif isinstance(p, np.ndarray):
                    u, v = places[id(p)]
                    ph, pw = p.shape
                    rows.append((op, 0, a[2] / pw, a[3] / ph, *a, u, v, pw, ph))
                else:
                    rows.append((op, p or 0, 0, 0, *a, 0, 0, 0, 0))
        if len(rows) > _PRIMS:
            raise OSError(f"{len(rows)} shapes at once")
        self.layers = np.array(rows, np.float32).reshape(-1, 12)
        self.speeds = np.array([i.speed for i in items], np.float32).reshape(-1, 2)
        self.moving = bool(self.speeds.any())
        self.noisy = any(r["do"] in (STATIC, FROSTED) for r in self.recipes)
        self.rate = max([r.get("rate", 0) for r in self.recipes], default=0)  # how often it changes by itself
        if self.edge and items[0].look.get("edge") == "beat":
            self.rate = ANIMATED_FPS

    def around(self, shifts: np.ndarray | None) -> tuple | None:
        """(x0, y0, x1, y1): what drawing it can touch."""
        if not self.items:
            return None
        lo, hi = self.records[:, :2], self.records[:, :2] + self.records[:, 2:4]
        if shifts is not None:
            lo, hi = lo + shifts, hi + shifts
        pad = self.edge[3] if self.edge else 0
        # (those that swell or wobble reach further: the "corners" shader)
        more = np.abs(self.floats[:, 36:38]) + np.maximum(self.floats[:, 34:35], 0) * self.records[:, 2:4] / 2
        if more.any():
            more = np.ceil(more).astype(int) + 1
            lo, hi = lo - more, hi + more
        return (*(int(v) - pad for v in lo.min(0)), *(int(v) + pad for v in hi.max(0)))


class _Atlas:
    """Small masks (outlines, blobs) in one texture, each sent to the card once."""

    def __init__(self, painter: "Painter"):
        w, h = _ATLAS
        self.painter = painter
        self.tex = painter.texture(w, h, R8, SRV)
        self.srv = painter.view(self.tex, SRV)
        self.turn = 0  # how often it was started over
        self._reset()

    def _reset(self) -> None:
        self.turn += 1
        self.at: dict = {}  # id(mask) -> (mask, x, y): holding it keeps its id its own
        self.x = self.y = self.row = 0

    def places(self, masks: list) -> dict:
        """{id(mask): (x, y)}, sending the new ones."""
        for full in (False, True):  # full: start over with only these
            if full or len(self.at) > 1024:
                self._reset()
            if all(id(m) in self.at or self._add(m) for m in masks):
                return {id(m): self.at[id(m)][1:] for m in masks}
        raise OSError("too many outlines at once")

    def _add(self, m: np.ndarray) -> bool:
        h, w = m.shape
        if self.x + w > _ATLAS[0]:
            self.x, self.y, self.row = 0, self.y + self.row, 0
        if w > _ATLAS[0] or self.y + h > _ATLAS[1]:
            return False
        self.painter.send(self.tex, m, self.x, self.y)
        self.at[id(m)] = (m, self.x, self.y)
        self.x, self.row = self.x + w, max(self.row, h)
        return True


class Painter(Device):
    """Draws Items into a texture of the monitor's size."""

    def __init__(self, left: int, top: int, width: int, height: int):
        super().__init__(left, top)
        self.left, self.top = left, top
        self.w, self.h = width, height
        self.peek, self.steam, self.shy = _Peek(), _Steam(), _Shy()
        self._trail = bytes(16 * _TRAIL)
        self.chips = b""  # Lively's: x, y, radius, which one
        self.mouse = _mouse
        try:
            self._make()
        except Exception:
            self.close()
            raise

    def _make(self) -> None:
        c = self.ctx
        ptrs = lambda index: quick(c, index, None, U32, U32, VP)  # noqa: E731 - start, count, objects
        self._cs_uav = quick(c, 68, None, U32, U32, VP, VP)
        self._cs, self._cs_srv, self._cs_const = quick(c, 69, None, VP, VP, U32), ptrs(67), ptrs(71)
        self._dispatch = quick(c, 41, None, U32, U32, U32)
        self._update = quick(c, 48, None, VP, U32, VP, VP, U32, U32)
        self._draw = quick(c, 21, None, U32, U32, U32, U32)
        self._ps_srv, self._vs_srv = ptrs(8), ptrs(25)
        self._ps_const, self._vs_const = ptrs(16), ptrs(7)
        self._targets = quick(c, 33, None, U32, VP, VP)
        self._wipe = quick(c, 50, None, VP, VP)
        self.copy = quick(c, 47, None, VP, VP)  # (into, from): a whole texture
        self._across, self._down, self._blur = (self.shader(s) for s in (_ACROSS, _DOWN, _BLUR))
        vs, ps = self.shader(_SHAPES, "corners", "vs"), self.shader(_SHAPES, "paint", "ps")
        self._item_shaders, self._edge_kit = (vs, ps), None
        self._job, self._screen = self.buffer(48, bind=CONSTANT), self.buffer(64 + 16 * (_TRAIL + lively.CHIPS), bind=CONSTANT)
        self._items, items = self.list_of(_ITEMS, 160)
        self._prims, prims = self.list_of(_PRIMS, 48)
        self._prims_srv, self._melt = prims, (self.shader(_MELT, "across"), self.shader(_MELT, "down"))
        rows, blobs = self.texture(*_BLOBS, R16F, SRV | UAV), self.texture(*_BLOBS, R8, SRV | UAV)
        self._blob_rows, self._blobs = ((self.view(t, SRV), self.view(t, UAV)) for t in (rows, blobs))
        self._loaded: _Scene | None = None  # whose layers are on the card
        # room for a whole screen of the smallest blocks (2 px), plus one block of overhang
        self._cw, self._rh, self._ch = self.w // 2 + 520, self.h + 1040, self.h // 2 + 520
        rows, cells, smooth = (self.texture(self._cw, h, RGBA16F, SRV | UAV) for h in (self._rh, self._ch, self._ch))
        self._rows, self._cells, self._smooth = ((self.view(t, SRV), self.view(t, UAV)) for t in (rows, cells, smooth))
        self.atlas = _Atlas(self)
        effects._grain_for(1, 1)  # makes the noise
        grain = np.ascontiguousarray(effects._grain[:, :, 0])
        grain_tex = self.texture(grain.shape[1], grain.shape[0], R8, SRV, first=(grain.ctypes.data, grain.shape[1]))
        ew, eh = -(-self.w // 4), -(-self.h // 4)
        self._exempt = self.texture(ew, eh, R8, SRV)
        self._exempt_now: np.ndarray | None = None
        self._frame = self.texture(self.w, self.h, BGRA8, SRV)   # pictures that aren't on the card
        self._frame_srv = self.view(self._frame, SRV)
        self._images: dict = {}   # (w, h) -> [texture, view, the array in it]
        self._opened: dict = {}   # id(SharedPicture) -> (view, taking turns, objects, the picture)
        blend = (U32 * 66)(0, 0, *([1, 2, 6, 1, 2, 6, 1, 15] * 8))  # premultiplied, over
        self._blend = self.create(20, "CreateBlendState", ctypes.byref(blend))
        raster = (U32 * 10)(3, 1, 0, 0, 0, 0, 1, 0, 0, 0)            # filled, both sides
        self._raster = self.create(22, "CreateRasterizerState", ctypes.byref(raster))
        sampler = (U32 * 13)(0x14, 3, 3, 3, 0, 1, 1, 0, 0, 0, 0, 0, 0x7F7FFFFF)  # linear, clamped
        self._sampler = self.create(23, "CreateSamplerState", ctypes.byref(sampler))
        # none of this changes from one drawing to the next (nothing else uses this device)
        self._vs, self._ps = quick(c, 11, None, VP, VP, U32), quick(c, 9, None, VP, VP, U32)
        self._vs(vs, None, 0)
        self._ps(ps, None, 0)
        quick(c, 24, None, U32)(5)  # triangle strip
        quick(c, 35, None, VP, VP, U32)(self._blend, None, 0xFFFFFFFF)
        quick(c, 43, None, VP)(self._raster)
        self._viewport = quick(c, 44, None, U32, VP)
        self._viewport(1, (ctypes.c_float * 6)(0, 0, self.w, self.h, 0, 1))
        ptrs(10)(0, 1, (VP * 1)(self._sampler))
        self._vs_const(0, 1, (VP * 1)(self._screen))
        self._ps_const(0, 1, (VP * 1)(self._screen))
        self._cs_const(0, 1, (VP * 1)(self._job))
        self._vs_srv(0, 1, (VP * 1)(items))
        self._ps_srv(0, 2, (VP * 2)(items, prims))
        self._ps_srv(4, 3, (VP * 3)(self.atlas.srv, self.view(grain_tex, SRV), self.view(self._exempt, SRV)))
        self._ps_srv(10, 1, (VP * 1)(self._blobs[0]))

    def close(self) -> None:
        for _, _, objs, _ in getattr(self, "_opened", {}).values():
            for o in objs:
                release(o)
        self._opened = {}
        super().close()

    # --- getting things onto the card
    def send(self, tex, a: np.ndarray, x: int = 0, y: int = 0) -> None:
        """A picture (contiguous rows) into a texture at (x, y)."""
        h, w = a.shape[:2]
        self._update(tex, 0, (U32 * 6)(x, y, 0, x + w, y + h, 1), a.ctypes.data, a.strides[0], 0)

    def _send_list(self, buf, a: np.ndarray) -> None:
        self._update(buf, 0, (U32 * 6)(0, 0, 0, a.nbytes, 1, 1), a.ctypes.data, 0, 0)

    def _send_const(self, buf, a) -> None:
        self._update(buf, 0, None, a, 0, 0)

    def _image(self, image: np.ndarray):
        h, w = image.shape[:2]
        got = self._images.get((w, h))
        if got is None:
            if len(self._images) >= 16:  # sizes come and go with the boxes
                old, view, _ = self._images.pop(next(iter(self._images)))
                for o in (old, view):
                    self._held.remove(o)
                    release(o)
            tex = self.texture(w, h, BGRA8, SRV)
            got = self._images[(w, h)] = [tex, self.view(tex, SRV), None]
        if got[2] is not image:
            self.send(got[0], np.ascontiguousarray(image))
            got[2] = image
        return got[1]

    def _open(self, shared):
        got = self._opened.get(id(shared))
        if got is None:
            if len(self._opened) >= 12:  # a capture that's gone since
                for o in self._opened.pop(next(iter(self._opened)))[2]:
                    release(o)
            tex, view = VP(), VP()
            check(_method(self.dev, 28, HR, VP, VP, VP)(self.dev, shared.handle, ctypes.byref(IID_TEXTURE2D),
                                                        ctypes.byref(tex)), "OpenSharedResource")
            turns = ask(tex, IID_KEYED_MUTEX, "IDXGIKeyedMutex")
            check(_method(self.dev, 7, HR, VP, VP, VP)(self.dev, tex, None, ctypes.byref(view)), "a view")
            got = self._opened[id(shared)] = (view, turns, (view, turns, tex), shared)
        return got

    def _upload(self, scene: _Scene, image: np.ndarray, shifts: np.ndarray) -> None:
        """The parts of a picture that isn't on the card that this scene's mosaics are made from."""
        import cv2
        for rec, (sx, sy) in zip(scene.records, shifts):
            if rec[7] in _ON_CELLS:
                x0, y0 = max(0, rec[4] + sx), max(0, rec[5] + sy)
                x1, y1 = min(self.w, rec[4] + sx + rec[6] * rec[10]), min(self.h, rec[5] + sy + rec[6] * rec[11])
                if x1 > x0 and y1 > y0:
                    self.send(self._frame, cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2BGRA), int(x0), int(y0))

    # --- drawing
    def paint(self, target, scene: _Scene | None, picture: Picture | None, shifts: np.ndarray | None = None,
              exempt: np.ndarray | None = None, t: float | None = None, under: tuple | None = None,
              over=None) -> None:
        """The scene over nothing at all (transparent) into target (a render-target view). shifts: how
        far each item has moved, whole pixels. exempt: worker._Exempt's grid; nothing is drawn there.
        under: (another scene, how strongly each of its items shows, 0..1, how far each has moved), drawn first. over: a view of
        the picture that's in target already: drawn over that, and mosaics made from it."""
        self._targets(1, (VP * 1)(target), None)
        if over is None:
            self._wipe(target, _FLOAT4())
        scenes = [s for s in (under[0] if under else None, scene) if s is not None and s.items]
        if not scenes:
            return
        t = time.perf_counter() if t is None else t  # (monotonic() only ticks 64 times a second on Windows)
        for s in scenes:
            s.records[:, 14:16] = under[2] if s is not scene else shifts if shifts is not None else 0
            if s.noisy:
                s.floats[:, 25:28] = np.random.randint(0, (1 << 20, 1024, 1024), (len(s.items), 3))
            self._change(s, t)
        if under and under[0] is scenes[0]:
            scenes[0].floats[:, 19] = under[1]
        if exempt is not None and exempt is not self._exempt_now:
            self.send(self._exempt, np.ascontiguousarray(exempt.astype(np.uint8)))
            self._exempt_now = exempt
        edge = scenes[-1].edge
        self._look = (0,) * 4, (0.0,) * 4, (0.0,) * 4
        if edge is not None:
            self._edge(target, scenes, edge, t, exempt is not None)
        source, turns = over, None
        if source is None and any(r["do"] in _ON_CELLS for s in scenes for r in s.recipes):
            if picture.shared is not None:
                source, turns, *_ = self._open(picture.shared)
                hr = _method(turns, 8, HR, ctypes.c_uint64, U32)(turns, 0, 8)
                if hr:  # being written over just now: the copy in memory instead
                    check(hr, "AcquireSync")
                    source = turns = None
            if source is None:
                for s in scenes:
                    self._upload(s, picture.image, s.records[:, 14:16])
                source = self._frame_srv
        try:
            for s in scenes:
                self._load(s)
                for batch in self._batches(s.records):
                    self._mosaics(s.records, batch, source)
                    self._send_list(self._items, s.records)
                    self._shapes(target, s, batch, exempt is not None)
        finally:
            if turns is not None:
                _method(turns, 9, HR, ctypes.c_uint64)(turns, 0)

    def _load(self, s: _Scene) -> None:
        """A scene's layers onto the card, and its melted ellipses worked out."""
        if self._loaded is s:
            return
        self._send_list(self._prims, s.layers)
        if s.melts:
            none = (VP * 1)()
            self._ps_srv(10, 1, none)
            for shader, into, source, more in zip(self._melt, (self._blob_rows[1], self._blobs[1]),
                                                  ((self._prims_srv, None), (None, self._blob_rows[0])), (2, 0)):
                self._cs_uav(0, 1, (VP * 1)(into), None)
                self._cs(shader, None, 0)
                self._cs_srv(0, 2, (VP * 2)(*source))
                for job, w, h, reach in s.melts:
                    self._send_const(self._job, job)
                    self._dispatch(-(-w // 8), -(-(h + more * reach) // 8), 1)
                self._cs_srv(0, 2, (VP * 2)())
                self._cs_uav(0, 1, none, None)
            self._ps_srv(10, 1, (VP * 1)(self._blobs[0]))
        self._loaded = s

    def _change(self, s: _Scene, t: float) -> None:
        """What's different at time t in styles that change by themselves."""
        for n, r in enumerate(s.recipes):
            if "pulse" in r:
                shows = effects.pulse_visibility if r["pulse"] == "pulse" else effects.beat_visibility
                s.floats[n, 24] = min(1.0, max(0.0, shows(s.items[n].look, r["visible"], t)))
            elif r["do"] == GLITCH:
                s.records[n, 29] = int(t * effects.GLITCH_FPS) & 0xFFFF
        if any("peek" in r for r in s.recipes):
            x, y = self.mouse()
            x, y = x - self.left, y - self.top
            lo = s.records[:, :2] + s.records[:, 14:16]
            on = bool(((lo <= (x, y)) & (lo + s.records[:, 2:4] > (x, y))).all(1).any())
            opened = self.peek.update(t, on)
            for n, r in enumerate(s.recipes):
                if "peek" in r:
                    s.floats[n, 20:24] = x + 0.5, y + 0.5, r["peek"][0], r["peek"][1] * opened
        if any("moves" in r for r in s.recipes):
            self._tease(s, t)

    def _tease(self, s: _Scene, t: float) -> None:
        """Where the teases that move by themselves, or with the mouse, are at time t."""
        kinds = {r.get("moves") for r in s.recipes}
        if kinds & {"steam", "smoke", "shy"}:
            x, y = self.mouse()
            x, y = x - self.left, y - self.top
            lo = s.records[:, :2] + s.records[:, 14:16]
            far = np.maximum(np.maximum(lo - (x, y), (x, y) - lo - s.records[:, 2:4] + 1), 0)
            far = np.hypot(far[:, 0], far[:, 1])  # px from the mouse to each area
            if kinds & {"steam", "smoke"}:
                those = [(r, i) for r, i in zip(s.recipes, s.items) if r.get("moves") in ("steam", "smoke")]
                wide, r = max(r["wide"] for r, _ in those), those[0][0]
                self._trail = self.steam.update(t, (x, y), wide, bool((far == 0).any()), [i for _, i in those],
                                                r["limit"] / r["visible"])
            if "shy" in kinds:
                shut = self.shy.update(t, float(np.clip(1 - far / (0.7 * s.records[:, 2:4].min(1) + 40), 0, 1).max()))
        for n, r in enumerate(s.recipes):
            kind, (w, h) = r.get("moves"), s.records[n, 2:4]
            if kind == "almost":
                s.floats[n, 24] = effects.almost_visibility(s.items[n].look, r["visible"], t)
            elif kind == "shy":
                s.floats[n, 24] = r["visible"] * (1 - shut)
            elif kind == "tiles":
                s.floats[n, 25] = t / TILE_S % 4096
            elif kind == "puzzle":
                s.floats[n, 25] = t / SHUFFLE_S % 4096
            elif kind == "searchlight":
                go = effects.sweep(t / SWEEP_S)
                s.floats[n, 25:27] = go * (0.906 * w + 0.423 * h + 2 * r["wide"]) - r["wide"], r["wide"]
            elif kind == "tide":  # the share of a box outside k of its size is 1 - k * k
                k = effects.tide(t / TIDE_S)
                s.floats[n, 24:26] = max(0.0, 1 - r["shows"] * k) ** 0.5, t % 3600
            elif kind == "curtain":
                s.floats[n, 24:27] = effects.curtain_open(s.items[n].look, r["shows"], t), t % 3600, r["wide"]
            elif kind == "smoke":
                s.floats[n, 25:27] = t % 3600, r["puff"]
            elif kind in ("shatter", "hologram"):
                s.floats[n, 25] = t % 3600

    def _edge(self, target, scenes: list, edge: tuple, t: float, exempt: bool) -> None:
        """What goes around the censors, drawn before them; and the blurred masks a soft edge needs."""
        if self._edge_kit is None:
            w, h = -(-self.w // 2), -(-self.h // 2)
            first = self.texture(w, h, R8, SRV | RTV)
            pair = [self.texture(w, h, R16F, SRV | UAV) for _ in range(2)]
            self._edge_kit = (self.shader(_SHAPES, "mask", "ps"), self.shader(_SHAPES, "around", "vs"),
                              self.shader(_SHAPES, "rim", "ps"), self.shader(_SPREAD),
                              self.view(first, RTV), self.view(first, SRV), *((self.view(x, SRV), self.view(x, UAV)) for x in pair))
        mask, around, rim, spread, into, masks, one, two = self._edge_kit
        kind, width, sigma, pad = edge
        w, h = -(-self.w // 2), -(-self.h // 2)
        boxes = [s.around(s.records[:, 14:16]) for s in scenes]
        x0, y0 = max(0, min(b[0] for b in boxes)), max(0, min(b[1] for b in boxes))
        x1, y1 = min(self.w, max(b[2] for b in boxes)), min(self.h, max(b[3] for b in boxes))
        if x1 <= x0 or y1 <= y0:
            return
        # 1. every shape into one mask, at half size
        self._ps_srv(8, 2, (VP * 2)())
        self._targets(1, (VP * 1)(into), None)
        self._wipe(into, _FLOAT4())
        self._viewport(1, (ctypes.c_float * 6)(0, 0, self.w / 2, self.h / 2, 0, 1))
        self._ps(mask, None, 0)
        for s in scenes:
            self._load(s)
            self._send_list(self._items, s.records)
            self._send_screen(exempt, 0)
            self._draw(4, len(s.items), 0, 0)
        self._targets(1, (VP * 1)(target), None)
        self._viewport(1, (ctypes.c_float * 6)(0, 0, self.w, self.h, 0, 1))
        # 2. blurred across, then down
        half = sigma / 2
        reach = int(np.ceil(2.5 * half))
        ax, ay = max(0, x0 // 2 - 2), max(0, y0 // 2 - 2)
        aw, ah = min(w, x1 // 2 + 3) - ax, min(h, y1 // 2 + 3) - ay
        up, down = max(0, ay - reach), min(h, ay + ah + reach)
        none = (VP * 1)()
        self._cs(spread, None, 0)
        for src, dst, step, (jx, jy, jw, jh) in ((masks, one[1], (1, 0), (ax, up, aw, down - up)),
                                                 (one[0], two[1], (0, 1), (ax, ay, aw, ah))):
            self._cs_uav(0, 1, (VP * 1)(dst), None)
            self._cs_srv(0, 1, (VP * 1)(src))
            self._send_const(self._job, (ctypes.c_int32 * 12)(jx, jy, jw, jh, *step, reach, int(half * 1000), w, h, 0, 0))
            self._dispatch(-(-jw // 8), -(-jh // 8), 1)
            self._cs_srv(0, 1, none)
            self._cs_uav(0, 1, none, None)
        # 3. drawn; or, soft, left for the items themselves
        look = scenes[-1].items[0].look
        strength = 0.3 + 0.7 * effects.beat(t, effects.beat_period(look)) if look.get("edge") == "beat" else 1.0
        ink = (*_rgb(color_bgr(look.get("edge_color", "white")))[:3], strength)
        self._look = (x0, y0, x1 - x0, y1 - y0), (kind, width, sigma, 0.0), ink
        self._ps_srv(8, 2, (VP * 2)(two[0], masks))
        if kind != 1:
            self._vs(around, None, 0)
            self._ps(rim, None, 0)
            self._send_screen(exempt, 0)
            self._draw(4, 1, 0, 0)
        else:
            self._look = self._look[0], (kind, width, sigma, float(pad)), ink
        self._vs(self._item_shaders[0], None, 0)
        self._ps(self._item_shaders[1], None, 0)

    def _send_screen(self, exempt: bool, first: int) -> None:
        area, edge, ink = self._look
        self._send_const(self._screen, struct.pack("8i8f", self.w, self.h, exempt, first, *area, *edge, *ink) + self._trail
                         + self.chips.ljust(16 * lively.CHIPS, b"\0"))

    def _batches(self, rec: np.ndarray):
        """Items in runs whose mosaics fit side by side in the working textures (nearly always all
        of them): [(item, its place in the first pass), ...]."""
        batch, x, y, high, cy, chigh = [], 0, 0, 0, 0, 0
        for n, r in enumerate(rec):
            if r[7] not in _ON_CELLS:
                batch.append((n, None))
                continue
            gw, gh, tall = int(r[10]), int(r[11]), int(r[11] * r[6])
            if x + gw > self._cw:
                x, y, cy, high, chigh = 0, y + high, cy + chigh, 0, 0
            if y + tall > self._rh or cy + gh > self._ch:
                yield batch
                batch, x, y, high, cy, chigh = [], 0, 0, 0, 0, 0
            r[8:10] = x, cy
            batch.append((n, (x, y)))
            x, high, chigh = x + gw, max(high, tall), max(chigh, gh)
        yield batch

    def _mosaics(self, rec: np.ndarray, batch: list, source) -> None:
        jobs = [(rec[n], at) for n, at in batch if at is not None]
        if not jobs:
            return
        none = (VP * 1)()
        self._ps_srv(2, 2, (VP * 2)())  # the working textures can't be read and written at once
        passes = [(self._across, source, self._rows[1], jobs), (self._down, self._rows[0], self._cells[1], jobs),
                  (self._blur, self._cells[0], self._smooth[1], [j for j in jobs if j[0][7] in _BLURRED])]
        for k, (shader, src, dst, todo) in enumerate(passes):
            if not todo:
                continue
            self._cs(shader, None, 0)
            self._cs_uav(0, 1, (VP * 1)(dst), None)
            self._cs_srv(0, 1, (VP * 1)(src))
            for r, (x, y) in todo:
                gx, gy, block, _, cx, cy, gw, gh = (int(v) for v in r[4:12])
                if k == 0:
                    job, across, down = (gx + int(r[14]), gy + int(r[15]), block, 0, x, y, gw, gh * block), gw, gh * block
                else:
                    job, across, down = (x, y, block, 0, cx, cy, gw, gh), gw, gh
                self._send_const(self._job, (ctypes.c_int32 * 12)(*job, self.w, self.h, 0, 0))
                self._dispatch(-(-across // 8), -(-down // 8), 1)
            self._cs_srv(0, 1, none)
            self._cs_uav(0, 1, none, None)
        self._ps_srv(2, 2, (VP * 2)(self._cells[0], self._smooth[0]))

    def _shapes(self, target, scene: _Scene, batch: list, exempt: bool) -> None:
        """A batch's items in order, in one go (one for each picture in between)."""
        first = 0
        while first < len(batch):
            n = batch[first][0]
            image = scene.recipes[n].get("image")
            last = first + 1
            if image is not None:
                self._ps_srv(7, 1, (VP * 1)(self._image(image)))
            else:
                while last < len(batch) and "image" not in scene.recipes[batch[last][0]]:
                    last += 1
            self._send_screen(exempt, n)
            self._draw(4, last - first, 0, 0)
            first = last

    def scene(self, items: list) -> _Scene:
        return _Scene(items, self.atlas)

    def read(self, tex) -> np.ndarray:
        """A texture's content, (h, w, 4), blue first (for the tests)."""
        d = TexDesc()
        _method(tex, 10, None, VP)(tex, ctypes.byref(d))
        stage = self.texture(self.w, self.h, d.fmt, usage=3, cpu=0x20000)
        _method(self.ctx, 47, None, VP, VP)(self.ctx, stage, tex)
        m = Mapped()
        check(_method(self.ctx, 14, HR, VP, U32, U32, U32, VP)(self.ctx, stage, 0, 1, 0, ctypes.byref(m)), "Map")
        try:
            rows = np.ctypeslib.as_array(ctypes.cast(m.p, ctypes.POINTER(ctypes.c_uint8)), (self.h, m.row))
            out = rows[:, :self.w * 4].reshape(self.h, self.w, 4)
            return out[..., [2, 1, 0, 3]] if d.fmt == RGBA8 else out.copy()
        finally:
            _method(self.ctx, 15, None, VP, U32)(self.ctx, stage, 0)
            self._held.remove(stage)
            release(stage)


class _SwapDesc(ctypes.Structure):  # DXGI_SWAP_CHAIN_DESC1
    _fields_ = [(n, U32) for n in ("w", "h", "fmt", "stereo", "sc", "sq", "usage", "count", "scaling", "effect",
                                   "alpha", "flags")]


class _PresentParams(ctypes.Structure):  # DXGI_PRESENT_PARAMETERS
    _fields_ = [("count", U32), ("rects", VP), ("scroll", VP), ("offset", VP)]


class _Fading(NamedTuple):
    item: Item
    since: float
    lasts: float
    how: int = 0           # it doesn't just fade: lively.KINDS
    moved: tuple = (0, 0)  # how far it had moved on by its speed when it went


def _same_place(a, b) -> bool:
    """Whether two rects are over half on top of each other."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return w > 0 and h > 0 and w * h * 2 > min(a[2] * a[3], b[2] * b[3])


def _same_shape(a: Item, b: Item) -> bool:
    return (a.rect == b.rect and len(a.layers) == len(b.layers)
            and all(p == q and r == s and (u is v or (isinstance(u, np.ndarray) and isinstance(v, np.ndarray)
                                                      and np.array_equal(u, v)) or
                                           (not isinstance(u, np.ndarray) and not isinstance(v, np.ndarray) and u == v))
                    for (p, r, u), (q, s, v) in zip(a.layers, b.layers)))


class _Live:
    """One monitor's censor on the graphics card, see-through around it. Any thread may call its methods."""

    def __init__(self, monitor: dict, hwnd: int | None, hz: float = 60.0):
        """hwnd: the see-through window to show it in (overlay.CardWindow); None: nowhere (tests).
        hz: how often the monitor redraws."""
        self.hz = hz
        self._fading: list[_Fading] = []
        self._under: _Scene | None = None          # those, ready to draw
        self._touched: tuple | None = None         # what the last drawing covered
        self._painted = 0.0
        self._late = False                         # a new place waits for the next refresh (_can_wait)
        self._last_shifts: np.ndarray | None = None
        self._ticking = threading.Event()          # something changes by itself: the clock runs
        self._clock: threading.Thread | None = None
        self._lively = lively.Lively()             # how the censors come, go, wobble, pulse and chip
        self.error = ""
        self.drawings = 0
        self.on_drawn = None                       # called after each drawing (tests)
        self._lock = threading.Lock()
        self._scene: _Scene | None = None
        self._when = 0.0
        self._exempt: np.ndarray | None = None
        self._still = False
        self._picture: Picture | None = None
        self._drawn: np.ndarray | None = None      # the picture the drawing on screen was made from
        self._recent: collections.deque = collections.deque(maxlen=KEEP_TIMES)
        self._painter = Painter(monitor["left"], monitor["top"], monitor["width"], monitor["height"])
        self._size = monitor["left"], monitor["top"], monitor["width"], monitor["height"]
        try:
            self._make_window(hwnd)
            with self._lock:
                self._paint()
        except Exception:
            self._painter.close()
            raise

    def _make_window(self, hwnd: int | None) -> None:
        p = self._painter
        factory, dxgi = p.made(ask(p.factory, IID_FACTORY2, "IDXGIFactory2")), p.made(ask(p.dev, IID_DXGI_DEVICE, "IDXGIDevice"))
        _method(dxgi, 10, HR, ctypes.c_int)(dxgi, 7)  # drawn before the detector's work, if the card allows
        chain = VP()
        desc = _SwapDesc(p.w, p.h, RGBA8, 0, 1, 0, 0x20, 3, 0, 3, 1, 0)  # flipped, premultiplied alpha
        check(_method(factory, 24, HR, VP, VP, VP, VP)(factory, p.dev, ctypes.byref(desc), None, ctypes.byref(chain)),
              "CreateSwapChainForComposition")
        p.made(chain)
        self._present = functools.partial(_method(chain, 8, HR, U32, U32), chain)
        self._present_part = functools.partial(_method(chain, 22, HR, U32, U32, VP), chain)
        self._back = VP()
        check(_method(chain, 9, HR, U32, VP, VP)(chain, 0, ctypes.byref(IID_TEXTURE2D), ctypes.byref(self._back)), "GetBuffer")
        self._target = p.view(p.made(self._back), RTV)
        if hwnd is None:
            return
        comp, target, visual = VP(), VP(), VP()
        iid = guid("C37EA93A-E7AA-450D-B16F-9746CB0407F3")
        check(ctypes.WinDLL("dcomp").DCompositionCreateDevice(dxgi, ctypes.byref(iid), ctypes.byref(comp)),
              "DCompositionCreateDevice")
        p.made(comp)
        check(_method(comp, 6, HR, VP, ctypes.c_int, VP)(comp, hwnd, 1, ctypes.byref(target)), "CreateTargetForHwnd")
        p.made(target)
        check(_method(comp, 7, HR, VP)(comp, ctypes.byref(visual)), "CreateVisual")
        p.made(visual)
        check(_method(visual, 15, HR, VP)(visual, chain), "SetContent")
        check(_method(target, 3, HR, VP)(target, visual), "SetRoot")
        check(_method(comp, 3, HR)(comp), "Commit")

    # --- from the worker
    def show(self, items: list, image: np.ndarray, when: float, exempt: np.ndarray | None = None,
             still: bool = False, fade_s: float = 0.0) -> bool:
        """Draw this now and keep it up to date with the picture. image: the picture it's for (used if
        the capture doesn't hand its pictures over itself); when: the time of the picture the items'
        places are from. still: leave it as it is until the next show(). fade_s: how long shapes that
        change or go take to fade out, under the new ones. False: it failed (error)."""
        with self._lock:
            if self.error:
                return False
            try:
                if self._picture is None or not any(p is image for p in self._recent):
                    self._picture = Picture(image, None, when)
                scene = self._painter.scene(items) if items else None
                if scene is None and self._scene is None and not self._fading:
                    return True
                turn = self._painter.atlas.turn
                self._fade(scene, 0.0 if still else fade_s, still)
                if scene is not None and turn != self._painter.atlas.turn:  # its outlines had to make room
                    scene = self._painter.scene(items)
                self._late = not still and exempt is self._exempt and self._can_wait(scene, when)
                self._scene, self._when, self._exempt, self._still = scene, when, exempt, still
                if not self._late:
                    self._paint()
                if not still and (self._late or self._rate(time.perf_counter())):
                    self._wake()
            except Exception as e:
                self._fail(e)
        return not self.error

    def _wake(self) -> None:
        """The clock has something to draw."""
        self._ticking.set()
        if self._clock is None:
            self._clock = threading.Thread(target=self._run_clock, name="card clock", daemon=True)
            self._clock.start()

    def _rate(self, now: float) -> float:
        """How often what's up needs drawing again by itself, times a second; 0: not at all."""
        rate = max(self._scene.rate, self._lively.rate(now)) if self._scene is not None else 0
        if self._fading:
            rate = max(rate, ANIMATED_FPS if any(f.how for f in self._fading) else FADE_FPS)
        return rate

    # --- from lively.Senses
    def heard(self, beat: float) -> None:
        with self._lock:
            if self.error or not self._lively.wants[0]:
                return
            was, self._lively.beat = self._lively.beat, beat
            if beat > 0.01 or was > 0.01:
                self._wake()

    def clicked(self, x: int, y: int) -> None:
        """The mouse was clicked at (x, y) on the desktop."""
        left, top, w, h = self._size
        with self._lock:
            if self.error or self._scene is None or not (left <= x < left + w and top <= y < top + h):
                return
            if self._lively.click(x - left, y - top, time.perf_counter(), self._last_shifts, touches):
                self._wake()

    def _shifts(self, scene: _Scene, when: float) -> np.ndarray:
        """How far each of a moving scene's items has moved from its time to the newest picture's."""
        return np.rint(scene.speeds * min(STALE_S, max(0.0, self._picture.when - when))).astype(np.int32)

    def _can_wait(self, scene: _Scene | None, when: float) -> bool:
        """Whether this needn't be drawn before the next refresh: it was drawn less than one ago, and
        this only puts the same moving censors a few pixels further. (The next picture, or the clock if
        there's none, draws it. Each new picture is drawn anyway, so this would be a second drawing
        for the same refresh, taking the card's time from the detector.)"""
        old = self._scene
        if (scene is None or old is None or not (scene.moving and old.moving) or self._last_shifts is None
                or time.perf_counter() - self._painted > 0.8 / self.hz
                or [len(i.layers) for i in scene.items] != [len(i.layers) for i in old.items]
                or any(a.look != b.look for a, b in zip(scene.items, old.items))):
            return False
        a, b = (np.array([i.rect for i in s.items], np.int32) for s in (scene, old))
        a[:, :2] += self._shifts(scene, when)
        b[:, :2] += self._last_shifts
        return bool(np.abs(a[:, :2] - b[:, :2]).max() <= WAIT_PX
                    and np.abs(a[:, :2] + a[:, 2:] - b[:, :2] - b[:, 2:]).max() <= WAIT_PX)

    def _fade(self, scene: _Scene | None, lasts: float, quiet: bool = False) -> None:
        """Shapes that change while the picture holds still stay a moment, fading, under the new ones:
        an outline that's redrawn melts into the next instead of jumping. The new shape is there in
        full from the start, so nothing is ever less covered for it. Not for moving pictures (an old
        shape would trail behind), nor see-through styles (two on top of each other are darker).
        A censor that went altogether goes the way [overlay] transition says, also in a moving picture.
        quiet: nothing does anything by itself."""
        old, now, shifts = self._scene, time.perf_counter(), self._last_shifts
        going = self._lively.follow(scene, now, quiet)
        lively.senses.want(self, *self._lively.wants)
        fades = lasts > 0 and not (scene is not None and scene.moving) and not (old is not None and old.moving)
        new = scene.items if scene is not None else []
        was = [] if quiet else [f for f in self._fading if now - f.since < f.lasts and (f.how or fades)]
        gone = []
        for n, i in enumerate(old.items if old is not None else ()):
            if i.image is not None or i.look.get("style") in TEASE or i.look.get("opens"):
                continue
            if n in going:
                moved = tuple(int(v) for v in shifts[n]) if shifts is not None else (0, 0)
                gone.append(_Fading(i, now, lively.GOES_S, going[n], moved))
            # one at a place: a shape redone several times in a row would pile up, and drawing
            # them all took the card's time from the detector just when a picture had appeared
            elif fades and not any(_same_shape(i, x) for x in new) and not any(_same_place(i.rect, f.item.rect) for f in was):
                gone.append(_Fading(i, now, lasts))
        if gone or len(was) != len(self._fading):
            self._fading = (was + gone)[-16:]
            self._under = self._painter.scene([f.item for f in self._fading]) if self._fading else None

    def _run_clock(self) -> None:
        """Draws again and again while something fades or changes by itself."""
        while not self._tick():
            pass

    def _tick(self) -> bool:
        """The clock's next drawing. True: it's over."""
        self._ticking.wait()
        with self._lock:
            if self.error:
                return True
            rate = 0 if self._still else self._rate(time.perf_counter())
            if self._late:
                rate = self.hz
            if not rate:
                self._ticking.clear()
                return False
            gap = 1 / min(rate, max(30.0, self.hz))
            due = self._painted + gap - time.perf_counter()
        if due > 0.0005:
            time.sleep(due)
        self._redraw(lambda: time.perf_counter() - self._painted >= 0.9 * gap)
        return False

    def drew(self, image: np.ndarray) -> bool:
        """Whether the drawing on screen is already made from this picture (or a newer one)."""
        with self._lock:
            order = {id(p): k for k, p in enumerate(self._recent)}
            drawn = self._drawn
            return drawn is image or (drawn is not None and id(image) in order
                                      and order.get(id(drawn), -1) >= order[id(image)])

    @property
    def moving(self) -> bool:
        """Whether what's drawn is being moved on by its speed."""
        scene = self._scene
        return scene is not None and scene.moving

    def animate(self) -> None:
        """Draw it again (styles that change by themselves do so on their own)."""
        self._redraw(lambda: True)

    # --- from the capture
    def picture(self, picture: Picture) -> None:
        """The screen changed: what's censored is redrawn from the new picture if it's moving or the
        picture under it changed."""
        with self._lock:
            self._picture = picture
            self._recent.append(picture.image)
        self._redraw(lambda: self._scene is not None and (self._scene.moving or self._changed_under(picture.image)))

    def forget(self) -> None:
        """The capture stopped handing pictures over."""
        with self._lock:
            self._recent.clear()

    def _redraw(self, needed) -> None:
        with self._lock:
            if self.error or (self._scene is None and not self._fading) or self._still:
                return
            try:
                if needed():
                    self._paint()
            except Exception as e:
                self._fail(e)

    def _changed_under(self, image: np.ndarray) -> bool:
        """Whether the picture under what's censored changed (every 8th line; the worker looks at the
        rest)."""
        old = self._drawn
        if old is None or old.shape != image.shape:
            return True
        for x, y, w, h in (i.rect for i in self._scene.items):
            if not np.array_equal(image[y:y + h:8, x:x + w], old[y:y + h:8, x:x + w]):
                return True
        return False

    def _paint(self) -> None:
        scene, pic, shifts = self._scene, self._picture, None
        if scene is not None and scene.moving:
            shifts = self._shifts(scene, self._when)
        self._late, self._last_shifts = False, shifts
        now = time.perf_counter()
        under = self._ready(now, shifts)
        self._painter.paint(self._target, scene, pic, shifts, self._exempt, under=under)
        self._put_up([s.around(s.records[:, 14:16]) for s in (scene, under[0] if under else None) if s is not None])
        self._painted = now
        self._drawn = pic.image if pic is not None else None
        self.drawings += 1
        if self.on_drawn is not None:
            self.on_drawn(scene, shifts)

    def _ready(self, now: float, shifts: np.ndarray | None) -> tuple | None:
        """The scene as lively has it at this moment, and (what fades or goes, how strongly each shows, how far each has
        moved), if anything still does."""
        if self._scene is not None:
            chips = self._lively.fill(self._scene, shifts, now, covers)
            self._painter.chips = np.array(chips, np.float32).tobytes()
        if self._under is not None:
            k = [min(1.0, (now - f.since) / f.lasts) for f in self._fading]
            if any(v < 1 for v in k):
                self._under.floats[:, 32:35] = [(-f.how, v, 0.35 * v * v * (f.how == lively.KINDS["slam"])) for f, v in zip(self._fading, k)]
                return (self._under, [(1.0 if v < 1 else 0.0) if f.how else 1 - v for f, v in zip(self._fading, k)],
                        [f.moved for f in self._fading])
            self._fading, self._under = [], None
        return None

    def _put_up(self, areas: list) -> None:
        """Shows the drawing. Windows is told which part of the window can be different from the last
        one, so it only has to put that part of the screen together again."""
        p, last = self._painter, self._touched
        areas = [a for a in areas if a is not None]
        now = (min(a[0] for a in areas), min(a[1] for a in areas), max(a[2] for a in areas), max(a[3] for a in areas)) if areas else ()
        self._touched = now
        both = [a for a in (last, now) if a]
        if last is None:  # the first one: all of it
            check(self._present(0, 0), "Present")
            return
        x0, y0, x1, y1 = ((max(0, min(a[0] for a in both)), max(0, min(a[1] for a in both)),
                           min(p.w, max(a[2] for a in both)), min(p.h, max(a[3] for a in both))) if both else (0, 0, 0, 0))
        if x1 <= x0 or y1 <= y0:
            x0, y0, x1, y1 = 0, 0, 1, 1
        rect = (ctypes.c_long * 4)(x0, y0, x1, y1)
        check(self._present_part(0, 0, ctypes.byref(_PresentParams(1, ctypes.addressof(rect), None, None))), "Present1")

    def _fail(self, e: Exception) -> None:
        self.error = str(e)[:160] or type(e).__name__

    def close(self) -> None:
        lively.senses.want(self, False, False)
        with self._lock:
            self.error = self.error or "closed"
            self._scene, self._fading, self._under = None, [], None
            self._painter.close()
            self._ticking.set()  # the clock sees `error` and ends


def _share(a: tuple, b: tuple) -> float:
    """How much of box a is inside box b."""
    return (max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
            * max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))) / max(1, a[2] * a[3])


class _Kept:
    """A copy of a picture, kept on the card until it's shown."""

    def __init__(self, painter: Painter):
        self.tex = painter.texture(painter.w, painter.h, RGBA8, SRV)
        self.view = painter.view(self.tex, SRV)
        self.image: np.ndarray | None = None
        self.when = 0.0


class _Checked(NamedTuple):
    """A picture that was checked, and what to censor in it."""
    kept: _Kept
    items: list
    exempt: np.ndarray | None
    due: float
    fade_s: float
    held: bool  # not yet, whatever the time (release())


class Card(_Live):
    """The same, and strict mode (strict(delay)): the window then isn't see-through but shows its own
    copy of the screen, a moment late, and only pictures that have been checked. keep() copies a
    picture on the card when its scan starts; show() says what to censor in it; it goes up `delay`
    seconds after it was on the real screen, or at once if checking took longer. Going by the
    picture's own time, video plays evenly, and what's found a little later is still in time: it goes
    on the pictures that wait as well (look_back)."""

    def __init__(self, monitor: dict, hwnd: int | None, hz: float = 60.0):
        self._delay: float | None = None
        self._pictures: collections.deque = collections.deque(maxlen=KEEP_TIMES)
        self._copies: list[_Kept] = []
        self._checking: _Kept | None = None      # the last one kept
        self.ahead = False                       # many are kept at once, each until show() or drop() (lookahead.Film)
        self._inhand: collections.deque = collections.deque()  # those
        self._waiting: collections.deque = collections.deque()  # _Checked, oldest first
        self._up: _Checked | None = None         # what the window shows
        self.lags: collections.deque = collections.deque(maxlen=256)  # how late each was shown (s)
        super().__init__(monitor, hwnd, hz)

    def strict(self, delay: float | None) -> bool:
        """Strict mode on, showing pictures this long after the real screen did, or off (None).
        True: it switched. What's shown stays up until the next show()."""
        with self._lock:
            switched = (delay is None) != (self._delay is None)
            self._delay = delay
            if switched:
                self._waiting.clear()
                self._inhand.clear()
                self._checking = None
                if delay is not None:
                    self._fading, self._under = [], None
            if len(self._copies) > self._most():  # a shorter delay now: give the card its memory back
                used = self._used()
                for k in [k for k in self._copies if not any(k is u for u in used)][self._most() - len(self._copies):]:
                    self._copies = [c for c in self._copies if c is not k]
                    self._painter.let_go(k.view)
                    self._painter.let_go(k.tex)
            return switched

    def _most(self) -> int:
        """How many copies there may be: being checked, waiting, on screen."""
        return 8 + int(120 * (self._delay or 0))

    def _used(self) -> list:
        return [k for k in (*(c.kept for c in self._waiting), *self._inhand, self._checking,
                            self._up.kept if self._up is not None else None) if k is not None]

    def lift(self) -> None:
        """Take the copy away: the real screen shows, until the next show()."""
        with self._lock:
            self._waiting.clear()
            if self._up is not None and not self.error:
                try:
                    self._clear_up()
                    self._paint()
                except Exception as e:
                    self._fail(e)

    def _clear_up(self) -> None:
        self._up = self._scene = self._under = None
        self._fading = []
        self._lively.follow(None, time.perf_counter(), True)

    def keep(self, image: np.ndarray, when: float) -> None:
        """This picture is about to be checked: keep a copy, to show it afterwards."""
        with self._lock:
            if self.error:
                return
            try:
                import cv2
                k = self._spare()
                p = next((p for p in reversed(self._pictures) if p.image is image), None)
                if p is None or p.shared is None or not self._copy_shared(p, k):
                    self._painter.send(k.tex, cv2.cvtColor(image, cv2.COLOR_BGR2RGBA))  # not on the card any more
                k.image, k.when = image, when
                self._checking = k
                if self.ahead:
                    self._inhand.append(k)
            except Exception as e:
                self._fail(e)

    def _spare(self) -> _Kept:
        used = [c.kept for c in self._waiting] + list(self._inhand) + ([self._up.kept] if self._up is not None else [])
        for k in self._copies:
            if not any(k is u for u in used):
                return k
        if len(self._copies) < self._most():
            self._copies.append(_Kept(self._painter))
            return self._copies[-1]
        # (never seen: the next ones were checked as well)
        return self._waiting.popleft().kept if self._waiting else self._inhand.popleft()

    def drop(self, image: np.ndarray) -> None:
        """This kept picture won't be shown."""
        with self._lock:
            self._inhand = collections.deque(k for k in self._inhand if k.image is not image)

    def _copy_shared(self, p: Picture, k: _Kept) -> bool:
        _, turns, (_, _, tex), _ = self._painter._open(p.shared)
        if _method(turns, 8, HR, ctypes.c_uint64, U32)(turns, 0, 8):
            return False
        try:
            if p.shared.number != p.number:
                return False
            self._painter.copy(k.tex, tex)
        finally:
            _method(turns, 9, HR, ctypes.c_uint64)(turns, 0)
        return True

    def release(self) -> None:
        """What waits (show(held=True)) may go up now."""
        with self._lock:
            for n, w in enumerate(self._waiting):
                self._waiting[n] = w._replace(held=False)
            self._ticking.set()

    def look_back(self, items: list, since: float, place) -> None:
        """These censors also go on the pictures still waiting, from the time `since` on, that don't
        have them yet. place(item, when): the items for it on the picture from that time."""
        with self._lock:
            for n, w in enumerate(self._waiting):
                if w.kept.when < since or w.kept is (self._checking if n == len(self._waiting) - 1 else None):
                    continue
                more = [e for i in items if i.image is None for e in place(i, w.kept.when)
                        if not any(_share(e.rect, j.rect) >= 0.75 for j in w.items)]
                if more:
                    self._waiting[n] = w._replace(items=[*w.items, *more])

    def show(self, items: list, image: np.ndarray, when: float, exempt: np.ndarray | None = None,
             still: bool = False, fade_s: float = 0.0, held: bool = False) -> bool:
        """held (strict mode): not before release()."""
        if self._delay is None:
            if self._up is not None:  # the copy's still there
                if not items:
                    self.lift()
                self._up = None
            return super().show(items, image, when, exempt, still, fade_s)
        with self._lock:
            if self.error:
                return False
            try:
                last = self._waiting[-1] if self._waiting else self._up
                k = next((k for k in (*self._inhand, self._checking, last.kept if last else None)
                          if k is not None and k.image is image), None)
                if k is None:  # not a picture that was kept
                    return True
                while self._inhand and self._inhand[0].when <= k.when:
                    self._inhand.popleft()
                self._still = False
                new = _Checked(k, items, exempt, k.when + self._delay, fade_s, held)
                if self._waiting and self._waiting[-1].kept is k:
                    self._waiting.pop()  # the same picture, checked further
                self._waiting.append(new)
                self._show_due(time.perf_counter())
                self._wake()
            except Exception as e:
                self._fail(e)
        return not self.error

    def _show_due(self, now: float) -> None:
        """The newest checked picture whose time has come."""
        new = None
        while self._waiting and self._waiting[0].due <= now and not self._waiting[0].held:
            new = self._waiting.popleft()
        if new is None:
            return
        first = self._up is None or self._up.kept is not new.kept
        # (made only now: a scene's outlines are only sure to be on the card until the next one's)
        scene, turn = self._painter.scene(new.items) if new.items else None, self._painter.atlas.turn
        self._fade(scene, new.fade_s)
        if scene is not None and turn != self._painter.atlas.turn:
            scene = self._painter.scene(new.items)
        self._up, self._scene, self._exempt = new, scene, new.exempt
        self._paint()
        if first:
            self.lags.append(time.perf_counter() - new.kept.when)

    def _paint(self) -> None:
        if self._up is None or self._delay is None:
            return super()._paint()
        p, now, up = self._painter, time.perf_counter(), self._up
        under = self._ready(now, None)
        p.copy(self._back, up.kept.tex)
        p.paint(self._target, self._scene, None, None, self._exempt, under=under, over=up.kept.view)
        check(self._present(0, 0), "Present")
        self._touched = self._last_shifts = None
        self._late = False
        self._painted, self._drawn = now, up.kept.image
        self.drawings += 1
        if self.on_drawn is not None:
            self.on_drawn(self._scene, None)

    def _run_clock(self) -> None:
        while not self.error:
            if self._delay is None:
                if self._tick():
                    return
                continue
            self._ticking.wait()
            with self._lock:
                if self.error:
                    return
                if self._delay is None:
                    continue
                try:
                    now = time.perf_counter()
                    self._show_due(now)
                    at = self._waiting[0].due if self._waiting and not self._waiting[0].held else None
                    rate = self._rate(now)
                    if rate:
                        gap = 1 / min(rate, max(30.0, self.hz))
                        if now - self._painted >= gap:
                            self._paint()
                        at = min(at or 1e18, self._painted + gap)
                    if at is None:
                        self._ticking.clear()
                        continue
                except Exception as e:
                    self._fail(e)
                    return
            time.sleep(min(0.002, max(0.0002, at - time.perf_counter())))  # (a new one may be due sooner)

    def picture(self, picture: Picture) -> None:
        with self._lock:
            self._pictures.append(picture)
        if self._delay is None:
            super().picture(picture)

    def forget(self) -> None:
        with self._lock:
            self._pictures.clear()
        super().forget()


KEEP_TIMES = 8  # how many of the last pictures it can tell apart
