/** @odoo-module **/
// A small WebGL 2 renderer made for the city of the dashboard: instanced blocks with windows, a sun that sets,
// shadows, water that mirrors the buildings, light beams, particles and bloom. No library is needed.

const VERTEX = `#version 300 es
precision highp float;
layout(location=0) in vec3 a_point;
layout(location=1) in vec3 a_normal;
layout(location=2) in vec4 i_place;   // foot of the block, kind of material
layout(location=3) in vec4 i_size;    // size, seed
layout(location=4) in vec4 i_color;   // colour, glow
layout(location=5) in vec4 i_more;    // storey, delay of the landing, dim, share of lit windows
uniform mat4 u_view;
uniform mat4 u_light;
uniform float u_time, u_explode;
out vec3 v_world, v_normal, v_local, v_size;
out vec4 v_color, v_more, v_shadow;
flat out float v_kind, v_seed;
void main() {
    vec3 world = i_place.xyz + a_point * i_size.xyz;
    float t = clamp((u_time - i_more.y) / .75, 0., 1.);
    world.y += i_more.x * u_explode + pow(1. - t, 3.) * 7.;
    if (t <= 0.) world = i_place.xyz;
    if (i_place.w == 3.) world.xz += sin(u_time * 1.3 + i_place.xz * 2.) * .035 * a_point.y;
    v_world = world;
    v_normal = normalize(a_normal / max(i_size.xyz, vec3(.001)));
    v_local = a_point;
    v_size = i_size.xyz;
    v_color = i_color;
    v_more = i_more;
    v_kind = i_place.w;
    v_seed = i_size.w;
    v_shadow = u_light * vec4(world, 1.);
    gl_Position = u_view * vec4(world, 1.);
}`;

const SKY = `
uniform float u_night, u_time;
uniform vec3 u_sun, u_sunColor;
float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
vec3 sky(vec3 dir, float detail) {
    float h = clamp(dir.y, 0., 1.);
    vec3 day = mix(vec3(.72, .86, .98), vec3(.16, .40, .78), pow(h, .55));
    vec3 dusk = mix(vec3(1.05, .47, .26), vec3(.17, .16, .42), pow(h, .42));
    vec3 night = mix(vec3(.115, .11, .27), vec3(.008, .014, .05), pow(h, .5));
    night += vec3(.22, .07, .25) * pow(1. - h, 9.);
    vec3 color = u_night < .5 ? mix(day, dusk, smoothstep(.12, .5, u_night)) : mix(dusk, night, smoothstep(.5, .92, u_night));
    float toward = clamp(dot(dir, u_sun), 0., 1.);
    color += u_sunColor * (pow(toward, 900.) * 6. + pow(toward, 24.) * .22);
    if (detail > .5 && u_night > .6) {
        vec2 cell = vec2(atan(dir.x, dir.z) * 90., dir.y * 150.);
        float star = hash(floor(cell));
        float spot = 1. - smoothstep(.0, .32, length(fract(cell) - .5));
        color += step(.982, star) * spot * (.6 + .4 * sin(u_time * 2. + star * 900.)) * smoothstep(.6, 1., u_night) * smoothstep(.02, .2, h);
    }
    return color;
}`;

const FRAGMENT = `#version 300 es
precision highp float;
precision highp sampler2DShadow;
in vec3 v_world, v_normal, v_local, v_size;
in vec4 v_color, v_more, v_shadow;
flat in float v_kind, v_seed;
uniform vec3 u_eye;
uniform sampler2DShadow u_shadow;
uniform float u_clip, u_fog;
out vec4 color;
${SKY}
float lit(vec3 normal) {
    vec3 p = v_shadow.xyz / v_shadow.w * .5 + .5;
    if (p.x < 0. || p.x > 1. || p.y < 0. || p.y > 1. || p.z > 1.) return 1.;
    float bias = mix(.0022, .0006, clamp(dot(normal, u_sun), 0., 1.));
    float sum = 0.;
    for (int x = -1; x <= 1; x++) for (int y = -1; y <= 1; y++)
        sum += texture(u_shadow, vec3(p.xy + vec2(x, y) * .00055, p.z - bias));
    return sum / 9.;
}
void main() {
    if (v_world.y < u_clip) discard;
    vec3 n = normalize(v_normal);
    vec3 look = normalize(v_world - u_eye);
    vec3 base = v_color.rgb;
    float glow = abs(v_color.a);
    if (v_color.a < 0.) glow *= .45 + .55 * sin(u_time * 4.2 + v_seed * 3.);
    vec3 glowing = vec3(0.);
    float shine = .0;
    int kind = int(v_kind + .5);
    if (kind == 7) {                                   // beam of light, added to the picture
        color = vec4(base * v_color.a * pow(clamp(1. - v_local.y, 0., 1.), 1.6) * (.75 + .25 * sin(v_world.y * 5. - u_time * 5.)), 1.);
        return;
    }
    if (kind == 8) {                                   // pool of light on the ground
        if (n.y < .5) discard;
        float r = length(v_local.xz) * 2.;
        color = vec4(base * v_color.a * pow(max(1. - r, 0.), 2.) * smoothstep(.35, .8, u_night), 1.);
        return;
    }
    if (kind == 9) {                                   // ring that opens around the chosen unit
        if (n.y < .5) discard;
        float r = length(v_local.xz) * 2.;
        float wave = fract(u_time * .55);
        float ring = smoothstep(.05, .0, abs(r - wave)) * (1. - wave) + smoothstep(.035, .0, abs(r - .72)) * .55;
        color = vec4(base * v_color.a * ring, 1.);
        return;
    }
    float dark = smoothstep(.35, .8, u_night);
    if (kind == 1) {                                   // storey of a unit: wall in the colour of the data, windows
        base = mix(base, vec3(.93), .07);
        if (abs(n.y) < .5) {
            float along = abs(n.x) > .5 ? v_local.z : v_local.x;
            float wide = abs(n.x) > .5 ? v_size.z : v_size.x;
            float count = max(2., floor(wide * 3. + .3));
            vec2 cell = vec2((along + .5) * count, v_local.y);
            float column = floor(cell.x);
            vec2 f = vec2(fract(cell.x), cell.y);
            vec2 soft = max(fwidth(cell), vec2(.004));
            float frame = smoothstep(.13 - soft.x, .13 + soft.x, f.x) * smoothstep(.87 + soft.x, .87 - soft.x, f.x)
                * smoothstep(.2 - soft.y, .2 + soft.y, f.y) * smoothstep(.84 + soft.y, .84 - soft.y, f.y);
            float bar = smoothstep(.025 + soft.x, .025, abs(f.x - .5));
            frame *= 1. - bar * .8;
            vec3 mirror = reflect(look, n);
            mirror.y = abs(mirror.y);
            float edge = pow(1. - clamp(dot(-look, n), 0., 1.), 3.);
            vec3 glass = mix(base * .3 + vec3(.01, .015, .03), sky(mirror, 0.), .28 + .6 * edge);
            float on = step(hash(vec2(column + v_seed * 7.13, v_seed * 3.7 + n.x * 2. + n.z)), v_more.w);
            vec3 lamp = mix(vec3(1.5, .92, .42), vec3(1.25, 1.12, .9), hash(vec2(v_seed, column)));
            glass += lamp * on * dark * (1.15 - .55 * f.y) * (1. - v_more.z);
            base = mix(base, glass, frame);
            shine = frame;
            float rim = smoothstep(.055, .0, v_local.y) + smoothstep(.955, 1., v_local.y);
            glowing += v_color.rgb * rim * (.75 * dark + glow * 1.7) * (1. - v_more.z);
        }
        glowing += v_color.rgb * (glow * .55 + dark * .3) * (1. - v_more.z) * (1. - shine);
    } else if (kind == 2) {
        color = vec4(mix(base * .75, base * (1. + glow), max(dark, .25)), 1.);
        return;
    } else if (kind == 4) {                            // the city far away
        vec2 cell = vec2((abs(n.x) > .5 ? v_world.z : v_world.x) * 2.2, v_world.y * 2.6);
        float on = step(.62, hash(floor(cell) + v_seed));
        vec2 f = fract(cell);
        float window = step(.22, f.x) * step(f.x, .78) * step(.25, f.y) * step(f.y, .78) * step(abs(n.y), .5);
        glowing += mix(vec3(1.2, .78, .4), vec3(.5, .8, 1.3), hash(vec2(v_seed, 2.))) * on * window * dark * .75;
    } else if (kind == 5) {                            // asphalt
        base *= .9 + .1 * hash(floor(v_world.xz * 22.));
    } else if (kind == 6) {                            // pool
        base = mix(base, sky(vec3(0., 1., 0.), 0.), .25);
        float wave = sin(v_world.x * 22. + u_time * 2.) * sin(v_world.z * 19. - u_time * 1.6);
        glowing += base * (.12 + .55 * dark) * (1. + .3 * wave);
    }
    float sun = max(dot(n, u_sun), 0.) * lit(n);
    vec3 around = mix(vec3(.30, .27, .25), sky(vec3(0., 1., 0.), 0.) * .75 + .12, n.y * .5 + .5);
    vec3 result = base * (u_sunColor * sun + around * mix(1., 1.35, dark)) * (1. - .72 * v_more.z);
    if (kind == 1) result = mix(result, base * (sun * u_sunColor * .25 + .8), shine * .7) * (1. - .55 * v_more.z);
    if (kind == 1 || (kind == 0 && v_more.w > 0.)) result = mix(result, base * (.75 + .35 * sun), .55 * (1. - dark) * (1. - shine) * (1. - v_more.z));
    result += glowing;
    float far = 1. - exp(-pow(length(v_world - u_eye) * u_fog, 2.2));
    color = vec4(mix(result, sky(normalize(vec3(look.x, .015, look.z)), 0.), far), 1.);
}`;

const DEPTH = `#version 300 es
precision mediump float;
void main() {}`;

const SCREEN = `#version 300 es
out vec2 v_uv;
void main() {
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    v_uv = p;
    gl_Position = vec4(p * 2. - 1., 0.99999, 1.);
}`;

const SKY_FRAGMENT = `#version 300 es
precision highp float;
in vec2 v_uv;
uniform mat4 u_inverse;
uniform vec3 u_eye;
out vec4 color;
${SKY}
void main() {
    vec4 far = u_inverse * vec4(v_uv * 2. - 1., 1., 1.);
    color = vec4(sky(normalize(far.xyz / far.w - u_eye), 1.), 1.);
}`;

const WATER_VERTEX = `#version 300 es
precision highp float;
uniform mat4 u_view;
uniform vec4 u_plane;                                  // half size, height
out vec3 v_world;
out vec4 v_clip;
void main() {
    vec2 p = vec2(gl_VertexID & 1, (gl_VertexID >> 1) & 1) * 2. - 1.;
    v_world = vec3(p.x * u_plane.x, u_plane.y, p.y * u_plane.x);
    v_clip = u_view * vec4(v_world, 1.);
    gl_Position = v_clip;
}`;

const WATER_FRAGMENT = `#version 300 es
precision highp float;
in vec3 v_world;
in vec4 v_clip;
uniform vec3 u_eye;
uniform sampler2D u_mirror;
uniform float u_fog, u_mirrored;
out vec4 color;
${SKY}
void main() {
    vec2 p = v_world.xz;
    float far = length(v_world - u_eye);
    float calm = 1. / (1. + far * .035);
    vec2 wave = vec2(
        cos(p.x * 1.7 + u_time * .9) + .6 * cos(p.x * 3.1 - p.y * 2.3 + u_time * 1.4) + .4 * cos(p.y * 6.3 + p.x * 4.1 + u_time * 2.1),
        sin(p.y * 1.9 - u_time * .8) + .6 * sin(p.y * 2.7 + p.x * 2.9 + u_time * 1.2) + .4 * sin(p.x * 5.7 - p.y * 5.1 + u_time * 1.9)) * .034 * calm;
    vec3 n = normalize(vec3(wave.x, 1., wave.y));
    vec3 look = normalize(v_world - u_eye);
    vec3 up = reflect(look, n);
    up.y = abs(up.y);
    vec3 mirror = sky(up, 0.);
    if (u_mirrored > .5) {
        vec2 uv = v_clip.xy / v_clip.w * .5 + .5;
        mirror = texture(u_mirror, clamp(uv + wave * vec2(.55, .9), .002, .998)).rgb;
    }
    float edge = .1 + .9 * pow(1. - clamp(dot(-look, n), 0., 1.), 4.);
    vec3 deep = mix(vec3(.02, .23, .34), vec3(.006, .018, .055), smoothstep(.2, .8, u_night));
    vec3 result = mix(deep, mirror, clamp(edge + .22, 0., .92));
    result += u_sunColor * pow(max(dot(up, u_sun), 0.), 260.) * 2.2;
    float fog = 1. - exp(-pow(far * u_fog, 2.2));
    color = vec4(mix(result, sky(normalize(vec3(look.x, .015, look.z)), 0.), fog), 1.);
}`;

const SPARK_VERTEX = `#version 300 es
precision highp float;
layout(location=0) in vec4 a_spark;                    // place, seed
layout(location=1) in vec4 a_tint;                     // colour, height it climbs
uniform mat4 u_view;
uniform float u_time, u_pixels;
out vec4 v_tint;
void main() {
    float life = fract(a_spark.w + u_time * (.1 + .12 * fract(a_spark.w * 7.7)));
    vec3 p = a_spark.xyz;
    p.y += life * a_tint.w;
    p.x += sin(u_time + a_spark.w * 40.) * .16;
    p.z += cos(u_time * .8 + a_spark.w * 70.) * .16;
    gl_Position = u_view * vec4(p, 1.);
    gl_PointSize = u_pixels * (.05 + .05 * fract(a_spark.w * 13.)) / gl_Position.w;
    v_tint = vec4(a_tint.rgb, sin(life * 3.1416));
}`;

const SPARK_FRAGMENT = `#version 300 es
precision mediump float;
in vec4 v_tint;
out vec4 color;
void main() {
    float r = length(gl_PointCoord - .5) * 2.;
    color = vec4(v_tint.rgb * v_tint.a * pow(max(1. - r, 0.), 2.) * 2.4, 1.);
}`;

const DOWN = `#version 300 es
precision highp float;
in vec2 v_uv;
uniform sampler2D u_source;
uniform float u_first, u_night;
out vec4 color;
void main() {
    vec2 s = 1. / vec2(textureSize(u_source, 0));
    vec3 c = texture(u_source, v_uv + s * vec2(-1., -1.)).rgb + texture(u_source, v_uv + s * vec2(1., -1.)).rgb
        + texture(u_source, v_uv + s * vec2(-1., 1.)).rgb + texture(u_source, v_uv + s).rgb;
    c *= .25;
    if (u_first > .5) {
        float bright = max(c.r, max(c.g, c.b));
        // one bad pixel must not spread over the picture
        if (!(bright < 1e4)) c = vec3(0.);
        c = min(c, vec3(6.)) * smoothstep(mix(1.25, .72, u_night), mix(2.4, 1.5, u_night), bright);
    }
    color = vec4(c, 1.);
}`;

const UP = `#version 300 es
precision highp float;
in vec2 v_uv;
uniform sampler2D u_source;
out vec4 color;
void main() {
    vec2 s = 1. / vec2(textureSize(u_source, 0));
    vec3 c = texture(u_source, v_uv).rgb * 4.;
    c += (texture(u_source, v_uv + s * vec2(1., 0.)).rgb + texture(u_source, v_uv - s * vec2(1., 0.)).rgb
        + texture(u_source, v_uv + s * vec2(0., 1.)).rgb + texture(u_source, v_uv - s * vec2(0., 1.)).rgb) * 2.;
    c += texture(u_source, v_uv + s).rgb + texture(u_source, v_uv - s).rgb
        + texture(u_source, v_uv + s * vec2(1., -1.)).rgb + texture(u_source, v_uv + s * vec2(-1., 1.)).rgb;
    color = vec4(c / 16., 1.);
}`;

const FINAL = `#version 300 es
precision highp float;
in vec2 v_uv;
uniform sampler2D u_source, u_bloom;
uniform float u_time;
out vec4 color;
void main() {
    vec3 c = texture(u_source, v_uv).rgb + texture(u_bloom, v_uv).rgb * .5;
    c *= .92;
    c = clamp((c * (2.51 * c + .03)) / (c * (2.43 * c + .59) + .14), 0., 1.);
    c = pow(c, vec3(1. / 1.12));
    c = max(mix(vec3(dot(c, vec3(.3, .59, .11))), c, 1.22), 0.);
    vec2 q = v_uv - .5;
    c *= 1. - dot(q, q) * .55;
    c += (fract(sin(dot(gl_FragCoord.xy + u_time, vec2(12.9898, 78.233))) * 43758.5453) - .5) / 160.;
    color = vec4(c, 1.);
}`;

// ── matrices, column by column ─────────────────────────────────────────
export function multiply(a, b) {
    const out = new Float32Array(16);
    for (let c = 0; c < 4; c++) {
        for (let r = 0; r < 4; r++) {
            out[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
        }
    }
    return out;
}

function lookAt(eye, target, up = [0, 1, 0]) {
    const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const unit = (a) => a.map((v) => v / (Math.hypot(...a) || 1));
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const z = unit(sub(eye, target)), x = unit(cross(up, z)), y = cross(z, x);
    return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -dot(x, eye), -dot(y, eye), -dot(z, eye), 1]);
}

function perspective(fov, aspect, near, far, shiftX, shiftY) {
    const f = 1 / Math.tan(fov / 2);
    return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, -shiftX, -shiftY, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]);
}

function orthographic(size, near, far) {
    return new Float32Array([1 / size, 0, 0, 0, 0, 1 / size, 0, 0, 0, 0, -2 / (far - near), 0, 0, 0, -(far + near) / (far - near), 1]);
}

export function invert(m) {
    const inv = new Float32Array(16);
    const s = [
        m[0] * m[5] - m[1] * m[4], m[0] * m[6] - m[2] * m[4], m[0] * m[7] - m[3] * m[4],
        m[1] * m[6] - m[2] * m[5], m[1] * m[7] - m[3] * m[5], m[2] * m[7] - m[3] * m[6]];
    const c = [
        m[8] * m[13] - m[9] * m[12], m[8] * m[14] - m[10] * m[12], m[8] * m[15] - m[11] * m[12],
        m[9] * m[14] - m[10] * m[13], m[9] * m[15] - m[11] * m[13], m[10] * m[15] - m[11] * m[14]];
    const det = s[0] * c[5] - s[1] * c[4] + s[2] * c[3] + s[3] * c[2] - s[4] * c[1] + s[5] * c[0];
    const d = det ? 1 / det : 0;
    inv[0] = (m[5] * c[5] - m[6] * c[4] + m[7] * c[3]) * d;
    inv[1] = (-m[1] * c[5] + m[2] * c[4] - m[3] * c[3]) * d;
    inv[2] = (m[13] * s[5] - m[14] * s[4] + m[15] * s[3]) * d;
    inv[3] = (-m[9] * s[5] + m[10] * s[4] - m[11] * s[3]) * d;
    inv[4] = (-m[4] * c[5] + m[6] * c[2] - m[7] * c[1]) * d;
    inv[5] = (m[0] * c[5] - m[2] * c[2] + m[3] * c[1]) * d;
    inv[6] = (-m[12] * s[5] + m[14] * s[2] - m[15] * s[1]) * d;
    inv[7] = (m[8] * s[5] - m[10] * s[2] + m[11] * s[1]) * d;
    inv[8] = (m[4] * c[4] - m[5] * c[2] + m[7] * c[0]) * d;
    inv[9] = (-m[0] * c[4] + m[1] * c[2] - m[3] * c[0]) * d;
    inv[10] = (m[12] * s[4] - m[13] * s[2] + m[15] * s[0]) * d;
    inv[11] = (-m[8] * s[4] + m[9] * s[2] - m[11] * s[0]) * d;
    inv[12] = (-m[4] * c[3] + m[5] * c[1] - m[6] * c[0]) * d;
    inv[13] = (m[0] * c[3] - m[1] * c[1] + m[2] * c[0]) * d;
    inv[14] = (-m[12] * s[3] + m[13] * s[1] - m[14] * s[0]) * d;
    inv[15] = (m[8] * s[3] - m[9] * s[1] + m[10] * s[0]) * d;
    return inv;
}

export function apply(m, [x, y, z]) {
    const w = m[3] * x + m[7] * y + m[11] * z + m[15];
    return [(m[0] * x + m[4] * y + m[8] * z + m[12]) / w, (m[1] * x + m[5] * y + m[9] * z + m[13]) / w,
            (m[2] * x + m[6] * y + m[10] * z + m[14]) / w, w];
}

// ── shapes: a foot at the origin, one unit wide and high ───────────────
function flat(triangles) {
    const data = [];
    for (const [a, b, c] of triangles) {
        const u = b.map((v, i) => v - a[i]), w = c.map((v, i) => v - a[i]);
        const n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]];
        const l = Math.hypot(...n) || 1;
        for (const p of [a, b, c]) {
            data.push(...p, n[0] / l, n[1] / l, n[2] / l);
        }
    }
    return new Float32Array(data);
}

function quads(list) {
    return flat(list.flatMap(([a, b, c, d]) => [[a, b, c], [a, c, d]]));
}

const SHAPES = {
    box: () => {
        const h = 0.5, p = (x, y, z) => [x * h, y, z * h];
        return quads([
            [p(-1, 0, 1), p(1, 0, 1), p(1, 1, 1), p(-1, 1, 1)], [p(1, 0, -1), p(-1, 0, -1), p(-1, 1, -1), p(1, 1, -1)],
            [p(1, 0, 1), p(1, 0, -1), p(1, 1, -1), p(1, 1, 1)], [p(-1, 0, -1), p(-1, 0, 1), p(-1, 1, 1), p(-1, 1, -1)],
            [p(-1, 1, 1), p(1, 1, 1), p(1, 1, -1), p(-1, 1, -1)], [p(-1, 0, -1), p(1, 0, -1), p(1, 0, 1), p(-1, 0, 1)]]);
    },
    roof: () => {
        const a = [-0.5, 0, 0.5], b = [0.5, 0, 0.5], c = [0.5, 0, -0.5], d = [-0.5, 0, -0.5], e = [-0.22, 1, 0], f = [0.22, 1, 0];
        return flat([[a, b, f], [a, f, e], [c, d, e], [c, e, f], [b, c, f], [d, a, e]]);
    },
    ball: () => {
        const triangles = [], rings = 6, parts = 9;
        const at = (i, j) => {
            const t = (i / rings) * Math.PI, f = (j / parts) * Math.PI * 2;
            return [Math.sin(t) * Math.cos(f) * 0.5, 0.5 - Math.cos(t) * 0.5, Math.sin(t) * Math.sin(f) * 0.5];
        };
        for (let i = 0; i < rings; i++) {
            for (let j = 0; j < parts; j++) {
                const a = at(i, j), b = at(i, j + 1), c = at(i + 1, j + 1), d = at(i + 1, j);
                if (i) {
                    triangles.push([a, c, b]);
                }
                if (i < rings - 1) {
                    triangles.push([a, d, c]);
                }
            }
        }
        return flat(triangles);
    },
};

export const STRIDE = 16; // numbers of one block: place + kind, size + seed, colour + glow, storey + delay + dim + lit

export class Engine {
    static create(canvas) {
        const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" });
        if (!gl) {
            return null;
        }
        try {
            return new Engine(canvas, gl);
        } catch (error) {
            console.warn("NewSky dashboard: the 3D city could not start, the simple model is used.", error);
            return null;
        }
    }

    constructor(canvas, gl) {
        this.canvas = canvas;
        this.gl = gl;
        this.wide = Boolean(gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float"));
        this.programs = {
            block: this.program(VERTEX, FRAGMENT), depth: this.program(VERTEX, DEPTH), sky: this.program(SCREEN, SKY_FRAGMENT),
            water: this.program(WATER_VERTEX, WATER_FRAGMENT), spark: this.program(SPARK_VERTEX, SPARK_FRAGMENT),
            down: this.program(SCREEN, DOWN), up: this.program(SCREEN, UP), final: this.program(SCREEN, FINAL),
        };
        this.shapes = {};
        for (const [name, make] of Object.entries(SHAPES)) {
            const data = make(), buffer = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
            gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
            this.shapes[name] = { buffer, count: data.length / 6 };
        }
        this.batches = {};
        this.empty = gl.createVertexArray();
        this.shadowSize = Math.min(2048, gl.getParameter(gl.MAX_TEXTURE_SIZE));
        this.shadow = this.shadowTarget();
        this.quality = 1;
        this.explode = 0;
        this.night = 1;
        this.time = 0;
        this.reach = 10;
    }

    program(vertex, fragment) {
        const gl = this.gl, id = gl.createProgram();
        for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
            const shader = gl.createShader(type);
            gl.shaderSource(shader, source);
            gl.compileShader(shader);
            if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS) && !gl.isContextLost()) {
                throw new Error(gl.getShaderInfoLog(shader));
            }
            gl.attachShader(id, shader);
        }
        gl.linkProgram(id);
        if (!gl.getProgramParameter(id, gl.LINK_STATUS) && !gl.isContextLost()) {
            throw new Error(gl.getProgramInfoLog(id));
        }
        const uniforms = {};
        const count = gl.getProgramParameter(id, gl.ACTIVE_UNIFORMS) || 0;
        for (let i = 0; i < count; i++) {
            const { name } = gl.getActiveUniform(id, i);
            uniforms[name] = gl.getUniformLocation(id, name);
        }
        return { id, uniforms };
    }

    /** Blocks of one shape. ``pass``: "solid", "far" (solid, no shadow) or "light" (added to the picture). */
    setBatch(name, shape, pass, data) {
        const gl = this.gl;
        let batch = this.batches[name];
        if (!batch) {
            batch = this.batches[name] = { vao: gl.createVertexArray(), buffer: gl.createBuffer(), shape, pass, size: 0 };
            gl.bindVertexArray(batch.vao);
            gl.bindBuffer(gl.ARRAY_BUFFER, this.shapes[shape].buffer);
            for (const [slot, offset] of [[0, 0], [1, 12]]) {
                gl.enableVertexAttribArray(slot);
                gl.vertexAttribPointer(slot, 3, gl.FLOAT, false, 24, offset);
            }
            gl.bindBuffer(gl.ARRAY_BUFFER, batch.buffer);
            for (let i = 0; i < 4; i++) {
                gl.enableVertexAttribArray(2 + i);
                gl.vertexAttribPointer(2 + i, 4, gl.FLOAT, false, STRIDE * 4, i * 16);
                gl.vertexAttribDivisor(2 + i, 1);
            }
            gl.bindVertexArray(null);
        }
        gl.bindBuffer(gl.ARRAY_BUFFER, batch.buffer);
        if (batch.size === data.length && data.length) {
            gl.bufferSubData(gl.ARRAY_BUFFER, 0, data);
        } else {
            gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
        }
        batch.size = data.length;
        batch.count = data.length / STRIDE;
        batch.shape = shape;
    }

    /** Sparks that climb: place, seed, colour, height for each. */
    setSparks(data) {
        const gl = this.gl;
        if (!this.sparks) {
            this.sparks = { vao: gl.createVertexArray(), buffer: gl.createBuffer() };
            gl.bindVertexArray(this.sparks.vao);
            gl.bindBuffer(gl.ARRAY_BUFFER, this.sparks.buffer);
            for (const slot of [0, 1]) {
                gl.enableVertexAttribArray(slot);
                gl.vertexAttribPointer(slot, 4, gl.FLOAT, false, 32, slot * 16);
            }
            gl.bindVertexArray(null);
        }
        gl.bindBuffer(gl.ARRAY_BUFFER, this.sparks.buffer);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        this.sparks.count = data.length / 8;
    }

    shadowTarget() {
        const gl = this.gl, texture = gl.createTexture(), buffer = gl.createFramebuffer();
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, this.shadowSize, this.shadowSize);
        for (const [key, value] of [
            [gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE],
            [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]]) {
            gl.texParameteri(gl.TEXTURE_2D, key, value);
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, texture, 0);
        gl.drawBuffers([gl.NONE]);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        return { texture, buffer };
    }

    target(width, height, depth) {
        const gl = this.gl, texture = gl.createTexture(), buffer = gl.createFramebuffer();
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.texStorage2D(gl.TEXTURE_2D, 1, this.wide ? gl.RGBA16F : gl.RGBA8, width, height);
        for (const [key, value] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
                                    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) {
            gl.texParameteri(gl.TEXTURE_2D, key, value);
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
        const made = { texture, buffer, width, height };
        if (depth) {
            made.depth = gl.createRenderbuffer();
            gl.bindRenderbuffer(gl.RENDERBUFFER, made.depth);
            gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, width, height);
            gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, made.depth);
        }
        return made;
    }

    free(target) {
        const gl = this.gl;
        gl.deleteTexture(target.texture);
        gl.deleteFramebuffer(target.buffer);
        gl.deleteRenderbuffer(target.depth || null);
        gl.deleteRenderbuffer(target.color || null);
    }

    resize() {
        const gl = this.gl;
        const ratio = Math.min(window.devicePixelRatio || 1, 2) * this.quality;
        const width = Math.max(2, Math.round(this.canvas.clientWidth * ratio)), height = Math.max(2, Math.round(this.canvas.clientHeight * ratio));
        if (this.targets && this.width === width && this.height === height) {
            return;
        }
        Object.values(this.targets || {}).flat().forEach((t) => this.free(t));
        this.width = this.canvas.width = width;
        this.height = this.canvas.height = height;
        const smooth = { buffer: gl.createFramebuffer(), color: gl.createRenderbuffer(), depth: gl.createRenderbuffer() };
        const samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES));
        gl.bindFramebuffer(gl.FRAMEBUFFER, smooth.buffer);
        for (const [buffer, format, slot] of [[smooth.color, this.wide ? gl.RGBA16F : gl.RGBA8, gl.COLOR_ATTACHMENT0],
                                              [smooth.depth, gl.DEPTH_COMPONENT24, gl.DEPTH_ATTACHMENT]]) {
            gl.bindRenderbuffer(gl.RENDERBUFFER, buffer);
            gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, format, width, height);
            gl.framebufferRenderbuffer(gl.FRAMEBUFFER, slot, gl.RENDERBUFFER, buffer);
        }
        const levels = [];
        for (let w = width, h = height, i = 0; i < 6 && Math.min(w, h) > 12; i++) {
            w = Math.max(2, w >> 1);
            h = Math.max(2, h >> 1);
            levels.push(this.target(w, h));
        }
        this.targets = { smooth: [smooth], flat: [this.target(width, height)], levels,
                         mirror: [this.target(Math.max(2, width >> 1), Math.max(2, height >> 1), true)] };
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }

    /** Eye and point looked at. ``shift``: the middle of the free part of the picture, -1 to 1. */
    setCamera(eye, target, shift = [0, 0]) {
        const far = this.reach * 30;
        this.eye = eye;
        this.away = Math.hypot(...eye.map((v, i) => v - target[i]));
        this.projection = perspective(0.62, this.width / this.height, 0.25, far, shift[0], shift[1]);
        this.view = multiply(this.projection, lookAt(eye, target));
        this.inverse = invert(this.view);
    }

    get sun() {
        // the sun goes down with ``night``; past the horizon the moon lights the city
        const n = this.night, side = 0.75;
        const height = n < 0.55 ? 0.95 - n * 1.5 : 0.35 + (n - 0.55) * 1.1;
        const v = n < 0.55 ? [side, height, 0.5] : [-side, height, 0.35];
        const l = Math.hypot(...v);
        const mix = (a, b, t) => a.map((x, i) => x + (b[i] - x) * Math.min(1, Math.max(0, t)));
        const color = n < 0.5 ? mix([1.3, 1.2, 1.05], [1.6, 0.78, 0.4], n * 2.2) : mix([1.1, 0.45, 0.35], [0.34, 0.42, 0.72], (n - 0.5) * 3);
        return { dir: v.map((x) => x / l), color };
    }

    use(name, uniforms) {
        const gl = this.gl, program = this.programs[name];
        gl.useProgram(program.id);
        for (const [key, value] of Object.entries(uniforms)) {
            const slot = program.uniforms[key];
            if (slot === undefined) {
                continue;
            }
            if (value.length === 16) {
                gl.uniformMatrix4fv(slot, false, value);
            } else if (value.length === 4) {
                gl.uniform4fv(slot, value);
            } else if (value.length === 3) {
                gl.uniform3fv(slot, value);
            } else if (value.texture !== undefined) {
                gl.activeTexture(gl.TEXTURE0 + value.unit);
                gl.bindTexture(gl.TEXTURE_2D, value.texture);
                gl.uniform1i(slot, value.unit);
            } else {
                gl.uniform1f(slot, value);
            }
        }
    }

    blocks(passes) {
        const gl = this.gl;
        for (const batch of Object.values(this.batches)) {
            if (batch.count && passes.includes(batch.pass)) {
                gl.bindVertexArray(batch.vao);
                gl.drawArraysInstanced(gl.TRIANGLES, 0, this.shapes[batch.shape].count, batch.count);
            }
        }
        gl.bindVertexArray(null);
    }

    screen(target, clear) {
        const gl = this.gl;
        gl.bindFramebuffer(gl.FRAMEBUFFER, target ? target.buffer : null);
        gl.viewport(0, 0, target ? target.width || this.width : this.width, target ? target.height || this.height : this.height);
        if (clear) {
            gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        }
    }

    triangle() {
        const gl = this.gl;
        gl.bindVertexArray(this.empty);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
    }

    render({ shadows, water }) {
        const gl = this.gl;
        const { dir, color } = this.sun;
        const common = { u_time: this.time, u_explode: this.explode, u_night: this.night, u_sun: dir, u_sunColor: color, u_fog: 0.115 / Math.max(this.reach, this.away * 0.36) };
        const size = this.reach * 1.25;
        const from = dir.map((v) => v * this.reach * 3);
        const light = multiply(orthographic(size, 0.1, this.reach * 6), lookAt(from, [0, 0, 0]));
        gl.enable(gl.DEPTH_TEST);
        gl.enable(gl.CULL_FACE);
        gl.depthMask(true);
        gl.disable(gl.BLEND);
        if (shadows) {
            gl.bindTexture(gl.TEXTURE_2D, null);
            gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadow.buffer);
            gl.viewport(0, 0, this.shadowSize, this.shadowSize);
            gl.clear(gl.DEPTH_BUFFER_BIT);
            this.use("depth", { ...common, u_view: light, u_light: light });
            this.blocks(["solid"]);
        }
        const map = { texture: this.shadow.texture, unit: 0 };
        const mirror = this.targets.mirror[0], smooth = this.targets.smooth[0], plain = this.targets.flat[0];
        const paint = (view, inverse, eye, clip) => {
            this.use("block", { ...common, u_view: view, u_light: light, u_eye: eye, u_shadow: map, u_clip: clip });
            this.blocks(["solid", "far"]);
            gl.depthFunc(gl.LEQUAL);
            this.use("sky", { ...common, u_inverse: inverse, u_eye: eye });
            this.triangle();
        };
        if (water.mirrored) {
            // the same city, upside down below the water
            const flip = new Float32Array([1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1, 0, 0, 2 * water.level, 0, 1]);
            const view = multiply(this.view, flip);
            this.screen(mirror, true);
            gl.frontFace(gl.CW);
            paint(view, invert(view), [this.eye[0], 2 * water.level - this.eye[1], this.eye[2]], water.level);
            gl.frontFace(gl.CCW);
        }
        this.screen(smooth, true);
        paint(this.view, this.inverse, this.eye, -1e4);
        gl.disable(gl.CULL_FACE);
        this.use("water", { ...common, u_view: this.view, u_eye: this.eye, u_plane: [this.reach * 12, water.level, 0, 0],
                            u_mirror: { texture: mirror.texture, unit: 1 }, u_mirrored: water.mirrored ? 1 : 0 });
        gl.bindVertexArray(this.empty);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        // light is added, and hides nothing
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE);
        gl.depthMask(false);
        this.use("block", { ...common, u_view: this.view, u_light: light, u_eye: this.eye, u_shadow: map, u_clip: -1e4 });
        this.blocks(["light"]);
        if (this.sparks && this.sparks.count) {
            this.use("spark", { ...common, u_view: this.view, u_pixels: this.height * 3.1 });
            gl.bindVertexArray(this.sparks.vao);
            gl.drawArrays(gl.POINTS, 0, this.sparks.count);
        }
        gl.depthMask(true);
        gl.disable(gl.BLEND);
        gl.disable(gl.DEPTH_TEST);
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, smooth.buffer);
        gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, plain.buffer);
        gl.blitFramebuffer(0, 0, this.width, this.height, 0, 0, this.width, this.height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
        const levels = this.targets.levels;
        let source = plain;
        levels.forEach((level, i) => {
            this.screen(level);
            this.use("down", { u_source: { texture: source.texture, unit: 0 }, u_first: i ? 0 : 1, u_night: this.night });
            this.triangle();
            source = level;
        });
        gl.enable(gl.BLEND);
        for (let i = levels.length - 1; i > 0; i--) {
            this.screen(levels[i - 1]);
            this.use("up", { u_source: { texture: levels[i].texture, unit: 0 } });
            this.triangle();
        }
        gl.disable(gl.BLEND);
        this.screen(null);
        this.use("final", { u_source: { texture: plain.texture, unit: 0 }, u_bloom: { texture: levels[0].texture, unit: 1 }, u_time: this.time % 10 });
        this.triangle();
        gl.bindVertexArray(null);
    }

    destroy() {
        const lose = this.gl.getExtension("WEBGL_lose_context");
        if (lose) {
            lose.loseContext();
        }
    }
}
