/** @odoo-module **/
// A small WebGL 2 renderer made for the project of the dashboard: instanced blocks with the materials of a real place,
// a sun that follows its real path, soft shadows, haze, and the exposure of a camera. No library is needed.
import { SITE_SHAPES, heading, smooth } from "./giza";

const VERTEX = `#version 300 es
precision highp float;
layout(location=0) in vec3 a_point;
layout(location=1) in vec3 a_normal;
layout(location=2) in vec4 i_place;   // foot of the block, kind of material
layout(location=3) in vec4 i_size;    // size, seed
layout(location=4) in vec4 i_color;   // colour, glow
layout(location=5) in vec4 i_more;    // storey, delay, dim (kinds 10 to 18: the way it faces), share of lit windows
uniform mat4 u_view;
uniform mat4 u_light;
uniform float u_time, u_explode;
out vec3 v_world, v_normal, v_local, v_size;
out vec4 v_color, v_more, v_shadow;
flat out float v_kind, v_seed;
void main() {
    vec3 p = a_point * i_size.xyz;
    vec3 n = normalize(a_normal / max(i_size.xyz, vec3(.001)));
    v_more = i_more;
    if (i_place.w == 18.) p.y += abs(a_point.x) * i_size.x * (.15 + .75 * sin(u_time * 8. + i_size.w * 40.) * step(.35, fract(u_time * .13 + i_size.w)));
    if (i_place.w >= 10. && i_place.w <= 18.) {
        float s = sin(i_more.z), c = cos(i_more.z);
        p.xz = vec2(c * p.x + s * p.z, c * p.z - s * p.x);
        n.xz = vec2(c * n.x + s * n.z, c * n.z - s * n.x);
        v_more.z = 0.;
    }
    vec3 world = i_place.xyz + p;
    world.y += i_more.x * u_explode;
    if (i_place.w == 3.) world.xz += sin(u_time * 1.1 + i_place.xz * 2.) * .016 * a_point.y * i_size.y;
    if (i_place.w == 13.) world.xyz += vec3(sin(u_time * .9 + i_place.x), .5 * sin(u_time * 1.7 + i_place.z + a_point.x * 6.), cos(u_time * .8 + i_place.z)) * .05 * dot(a_point.xz, a_point.xz) * i_size.x * 2.;
    v_world = world;
    v_normal = n;
    v_local = a_point;
    v_size = i_size.xyz;
    v_color = i_color;
    v_kind = i_place.w;
    v_seed = i_size.w;
    v_shadow = u_light * vec4(world, 1.);
    gl_Position = u_view * vec4(world, 1.);
}`;

const SKY = `
uniform float u_night, u_time;
uniform vec3 u_sun, u_sunColor;
float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }
float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    f = f * f * (3. - 2. * f);
    return mix(mix(hash(i), hash(i + vec2(1., 0.)), f.x), mix(hash(i + vec2(0., 1.)), hash(i + 1.), f.x), f.y);
}
float cloud(vec2 p) { return noise(p) * .5 + noise(p * 2.1 + 5.) * .27 + noise(p * 4.3 + 9.) * .15 + noise(p * 8.7) * .08; }
float dayPart() { return 1. - smoothstep(.0, .42, u_night); }
float nightPart() { return smoothstep(.46, .86, u_night); }
vec3 sky(vec3 dir, float detail) {
    float h = clamp(dir.y, 0., 1.), flatness = exp(-h * 9.);
    float toward = clamp(dot(dir, u_sun), 0., 1.), side = dot(normalize(dir.xz + 1e-4), normalize(u_sun.xz)) * .5 + .5;
    vec3 day = mix(vec3(.50, .60, .69), vec3(.085, .215, .47), pow(h, .48));
    day = mix(day, vec3(.74, .70, .60), exp(-h * 16.) * .62);
    vec3 dusk = mix(vec3(.30, .32, .38), vec3(.075, .13, .27), pow(h, .5));
    dusk = mix(dusk, mix(vec3(.46, .34, .29), vec3(1.25, .60, .20), side * side), flatness * .92);
    vec3 night = mix(vec3(.0125, .0165, .030), vec3(.0022, .0042, .0125), pow(h, .45)) + vec3(.030, .018, .008) * exp(-h * 11.);
    float d = dayPart(), k = nightPart();
    vec3 color = mix(mix(dusk, day, d), night, k);
    if (detail > .5) {
        if (dir.y > .015) {
            vec2 p = dir.xz / (dir.y + .12) * 1.1 + vec2(u_time * .004, 0.);
            float c = smoothstep(.50, .86, cloud(p * vec2(.8, 2.1))) * smoothstep(.015, .16, dir.y) * .62;
            vec3 shade = mix(mix(vec3(.95, .55, .32) * (.55 + .8 * side), vec3(.95), d), vec3(.02, .023, .032), k);
            color = mix(color, shade, c);
        }
        if (k > .1) {
            vec2 cell = vec2(atan(dir.x, dir.z) * 130., dir.y * 190.);
            float star = hash(floor(cell));
            float spot = 1. - smoothstep(.0, .22, length(fract(cell) - .5));
            color += step(.988, star) * spot * (.35 + .25 * sin(u_time * 1.5 + star * 900.)) * k * smoothstep(.05, .35, h);
        }
        float disc = mix(smoothstep(.99985, .99993, toward) * 14., smoothstep(.99990, .99994, toward) * 9., k);
        color += u_sunColor * disc;
    }
    color += u_sunColor * (pow(toward, 220.) * .22 + pow(toward, 12.) * .085) * (1. - k * .6);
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
uniform float u_fog, u_tint, u_metre;
out vec4 color;
${SKY}
float lit(vec3 normal) {
    vec3 p = v_shadow.xyz / v_shadow.w * .5 + .5;
    if (p.x < 0. || p.x > 1. || p.y < 0. || p.y > 1. || p.z > 1.) return 1.;
    float bias = mix(.0024, .0005, clamp(dot(normal, u_sun), 0., 1.));
    float sum = 0., turn = hash(gl_FragCoord.xy) * 6.283;
    mat2 spin = mat2(cos(turn), sin(turn), -sin(turn), cos(turn));
    for (int x = -1; x <= 1; x++) for (int y = -1; y <= 1; y++)
        sum += texture(u_shadow, vec3(p.xy + spin * vec2(x, y) * .00062, p.z - bias));
    return sum / 9.;
}
// a line of the given half width, that fades instead of flickering when it gets thinner than a point of the screen
float stripe(float at, float wide) {
    float f = abs(fract(at) - .5), w = fwidth(at);
    return (1. - smoothstep(wide, wide + w, .5 - f)) * clamp(1.4 - w * 1.6, 0., 1.);
}
void main() {
    vec3 n = normalize(v_normal);
    vec3 look = normalize(v_world - u_eye);
    vec3 base = v_color.rgb;
    float glow = abs(v_color.a);
    if (v_color.a < 0.) glow *= .6 + .4 * sin(u_time * 2.6 + v_seed * 3.);
    vec3 glowing = vec3(0.);
    float gloss = 0., rough = 60., open = 1.;             // mirror, how sharp it is, how much sky is seen from here
    float dark = nightPart(), d = dayPart();
    int kind = int(v_kind + .5);
    if (kind == 7) {                                   // beam of light, added to the picture
        color = vec4(base * v_color.a * pow(clamp(1. - v_local.y, 0., 1.), 1.8) * mix(.75, .3, dark), 1.);
        return;
    }
    if (kind == 8) {                                   // pool of light on the ground
        if (n.y < .5) discard;
        float r = length(v_local.xz) * 2.;
        color = vec4(base * v_color.a * pow(max(1. - r, 0.), 2.) * smoothstep(.38, .7, u_night), 1.);
        return;
    }
    if (kind == 9) {                                   // ring around the chosen unit
        if (n.y < .5) discard;
        float r = length(v_local.xz) * 2.;
        color = vec4(base * v_color.a * smoothstep(.03, .0, abs(r - .86 - .05 * sin(u_time * 2.))) * mix(.8, .22, dark), 1.);
        return;
    }
    if (kind == 1) {                                   // storey of a unit: rendered wall, cladding in the colour of the data, windows
        float tint = u_tint * (1. - v_more.z);
        vec3 wall = mix(vec3(.62, .52, .39), vec3(.70, .63, .52), v_seed) * (.94 + .1 * noise(v_world.xy * 7. + v_world.z * 7.));
        // paint in the sun is never as pure as a colour of the screen
        vec3 painted = mix(v_color.rgb, vec3(dot(v_color.rgb, vec3(.3, .55, .15))), .26) * .86 + .035;
        base = wall;
        if (abs(n.y) < .5) {
            float along = abs(n.x) > .5 ? v_local.z : v_local.x;
            float wide = abs(n.x) > .5 ? v_size.z : v_size.x;
            float count = max(2., floor(wide * 2. + .3));
            vec2 cell = vec2((along + .5) * count, v_local.y);
            float column = floor(cell.x);
            vec2 f = vec2(fract(cell.x), cell.y), soft = max(fwidth(cell), vec2(.004));
            // the cladding between the floors and beside the windows
            float inner = smoothstep(.035, .035 + soft.x, abs(along + .5)) * smoothstep(.035, .035 + soft.x, abs(.5 - along)) * smoothstep(.05, .05 + soft.y, f.y);
            vec3 clad = mix(wall, painted * (.92 + .12 * noise(vec2(along * 60., v_world.y * 3.))), .9 * tint);
            clad *= 1. - .22 * stripe(v_local.y * 7., .04) * inner;
            base = mix(wall, clad, inner);
            float low = mod(column + floor(v_seed * 9.), 2.) < .5 ? .08 : .26;   // a door to the balcony, or a window
            float left = smoothstep(.22 - soft.x, .22 + soft.x, f.x) * smoothstep(.78 + soft.x, .78 - soft.x, f.x);
            float hole = left * smoothstep(low - soft.y, low + soft.y, f.y) * smoothstep(.80 + soft.y, .80 - soft.y, f.y);
            float inside = smoothstep(.245 - soft.x, .245 + soft.x, f.x) * smoothstep(.755 + soft.x, .755 - soft.x, f.x)
                * smoothstep(low + .03 - soft.y, low + .03 + soft.y, f.y) * smoothstep(.77 + soft.y, .77 - soft.y, f.y);
            inside *= smoothstep(.012, .012 + soft.x, abs(f.x - .5));
            base = mix(base, vec3(.10, .092, .082), hole);      // dark aluminium frame
            // the room behind the glass: curtains, and a lamp in some of them
            float who = hash(vec2(column + v_seed * 7.13, floor(v_seed * 91.) + n.x * 2. + n.z));
            float curtain = smoothstep(.24, .26, abs(f.x - .5) + .22 * who);
            vec3 room = mix(vec3(.022, .024, .028), vec3(.34, .30, .24) * (.8 + .2 * sin(f.x * 90.)), curtain * .8) * (1. - .5 * f.y);
            float on = step(who, v_more.w) * smoothstep(.36, .62, u_night);
            vec3 lamp = mix(vec3(1., .52, .20), vec3(.92, .74, .50), hash(vec2(v_seed, column)));
            base = mix(base, room * 1.1, inside);
            glowing += lamp * on * inside * (.30 + .75 * curtain) * (.75 + .5 * f.y) * mix(.6, 1.25, dark);
            gloss = inside;
            rough = 900.;
            open = mix(1., .45, smoothstep(.72, 1., v_local.y));  // shade under the slab
            glowing += v_color.rgb * (1. - hole) * inner * tint * (dark * .085 + glow * mix(.28, .14, dark));
        }
    } else if (kind == 20) {                            // roof of a house, with its parapet
        vec2 q = abs(v_local.xz) * 2.;
        float inner = 1. - smoothstep(.84, .87, max(q.x, q.y));
        vec3 tiles = vec3(.42, .24, .15) * (.85 + .3 * hash(floor(v_world.xz * 14.)));
        base = mix(vec3(.66, .58, .46), mix(tiles, v_color.rgb, .88 * u_tint * (1. - v_more.z)), inner * step(.5, n.y));
        glowing += v_color.rgb * inner * step(.5, n.y) * u_tint * (1. - v_more.z) * (dark * .06 + glow * mix(.25, .12, dark));
    } else if (kind == 2) {                             // lamp
        color = vec4(base * mix(.35, 1. + glow, max(dark, smoothstep(.3, .45, u_night) * .6)), 1.);
        return;
    } else if (kind == 3 || kind == 13) {               // leaves
        float leaf = noise(v_world.xy * 23. + v_world.z * 17.) * .6 + noise(v_world.zy * 47.) * .4;
        if (kind == 3) {
            float facing = abs(dot(n, look));
            if (leaf > .42 + facing * 1.4) discard;
            n = normalize(n + (vec3(noise(v_world.yz * 31.), noise(v_world.xz * 29.), noise(v_world.xy * 27.)) - .5) * 1.3);
            open = .45 + .55 * v_local.y;
        } else {
            open = .75;
        }
        base *= .62 + .7 * leaf;
        // light that shines through the leaves
        glowing += base * u_sunColor * pow(max(dot(look, u_sun), 0.), 3.) * .35 * (1. - dark);
    } else if (kind == 5 || kind == 17) {               // asphalt
        base *= .82 + .3 * noise(v_world.xz * 34.) * noise(v_world.xz * 5.);
        if (kind == 17 && n.y > .5) {
            float across = v_local.x * v_size.x, way = v_local.z * v_size.z, w = fwidth(across);
            float line = 1. - smoothstep(.018, .018 + w, abs(abs(across) - 1.18));
            line = max(line, (1. - smoothstep(.018, .018 + w, abs(abs(across) - .72))) * step(fract(way * .55), .42));
            base = mix(base, vec3(.62), line * .8 * clamp(1. - w * 8., 0., 1.));
            float middle = 1. - smoothstep(.2, .2 + w, abs(across));
            base = mix(base, vec3(.40, .32, .21), middle);
            base = mix(base, vec3(.52, .40, .25), smoothstep(1.05, 1.45, abs(across) + .35 * noise(vec2(way * 1.3, across * 3.))));   // sand blown on the side
        }
        gloss = .02;
    } else if (kind == 6) {                            // pool
        vec2 q = v_world.xz * 9.;
        n = normalize(vec3((noise(q + u_time * .8) - .5) * .22, 1., (noise(q * 1.1 - u_time * .7) - .5) * .22));
        base *= .8 + .4 * pow(1. - abs(noise(q * 1.7 + u_time * .5) * 2. - 1.), 5.);
        glowing += base * dark * .28;
        gloss = .8;
        rough = 500.;
    } else if (kind == 10) {                           // courses of limestone
        float across = (abs(v_local.x) > abs(v_local.z) ? v_local.z : v_local.x) * v_size.x / u_metre, up = v_local.y * v_size.y / u_metre;
        float grain = noise(vec2(across * .05, up * .09) + v_seed * 7.) * .6 + noise(vec2(across * .21, up * .3)) * .4;
        float bed = up / 2.6 + (grain - .5) * .35;
        vec2 cell = vec2(across / 3.6 + hash(vec2(floor(bed), v_seed)), bed), size = fwidth(cell);
        float stoneTone = mix(hash(floor(cell)), .5, clamp(max(size.x, size.y) * 1.2 - .2, 0., 1.));
        base *= .66 + .34 * stoneTone + .34 * grain;
        base *= 1. - .5 * stripe(bed, .13) - .16 * stripe(cell.x, .05);
        base *= .86 + .22 * noise(vec2(across * .12, up * .015));                 // streaks of the rare rain
        if (v_seed > .5 && v_seed < 1.5) {               // what is left of the casing of Khafre
            float cap = smoothstep(.0, .012, v_local.y - .765 - (noise(vec2(across * .07, 3.)) - .5) * .06);
            base = mix(base, vec3(.72, .62, .48) * (.86 + .2 * grain), cap * .9);
            base *= 1. - .45 * (1. - smoothstep(.0, .012, abs(v_local.y - .765 - (noise(vec2(across * .07, 3.)) - .5) * .06)));
        }
        base = mix(base, vec3(.50, .38, .24), smoothstep(9., 2., up) * .7);        // rubble and sand at the foot
        n = normalize(n + vec3(grain - .5, (stoneTone - .5) * .5, .5 - grain) * .38);
        // the monuments are lit from the ground every evening
        glowing += base * vec3(1., .60, .26) * smoothstep(.5, .9, u_night) * (.10 + .55 * exp(-v_local.y * 2.6)) * (.55 + .45 * abs(n.z));
    } else if (kind == 11) {                           // the museum: translucent stone cut in triangles, folded roof
        if (n.y > .5) {
            base = vec3(.56, .50, .41) * (.93 + .1 * noise(v_world.xz * 2.)) * (1. - .2 * stripe(v_local.x * 60. / (1.2 + v_local.z), .06));
        } else if (n.y > -.5 && v_local.z > -.32 && abs(v_local.x) < .499) {
            vec2 p = vec2(v_local.x * v_size.x, v_local.y * v_size.y) / u_metre / 13.;
            float mass = 0., edge = 0., part = 1.;
            for (int i = 0; i < 3; i++) {
                vec2 t = vec2(p.x - p.y * .577, p.y * 1.155);
                vec2 f = fract(t), w = fwidth(t);
                float under = step(f.x + f.y, 1.), thin = max(w.x, w.y);
                float rim = min(min(f.x, f.y), abs(f.x + f.y - 1.) * .7);
                mass += mix(under, .5, clamp(thin * 2., 0., 1.)) * part;
                edge = max(edge, (1. - smoothstep(.03, .03 + thin, rim)) * part * clamp(1. - thin * 2., 0., 1.));
                p *= 2.;
                part *= .6;
            }
            base = mix(vec3(.40, .33, .25), vec3(.74, .65, .51), clamp(mass * .55, 0., 1.)) * (1. - .45 * edge);
            glowing += vec3(1., .66, .34) * (.12 + .5 * mass) * (1. - .7 * edge) * smoothstep(.42, .8, u_night) * mix(.4, .42, dark);
            gloss = .05;
        } else {
            base = vec3(.52, .45, .36);
        }
    } else if (kind == 12) {                           // paint of a car
        gloss = .35;
        rough = 300.;
    } else if (kind == 14) {                           // lights of a car
        color = vec4(base * mix(.3, 2.4, smoothstep(.3, .6, u_night)), 1.);
        return;
    } else if (kind == 15) {                           // sand
        vec2 p = v_world.xz;
        float far = length(v_world - u_eye), near = 1. / (1. + far * .03);
        float wide = cloud(p * .09), patchy = noise(p * .55) * .6 + noise(p * 1.9) * .4, fine = noise(p * 21.) * near;
        fine += step(.93, hash(floor(p * 16.))) * clamp(1.3 - far * .07, 0., 1.) * .8;      // pebbles
        float ripple = sin((p.x * .55 + p.y) * 9. + noise(p * .9) * 9. + noise(p * .21) * 14.) * near * smoothstep(.35, .7, wide);
        base = mix(vec3(.45, .325, .19), vec3(.56, .43, .275), wide) * (.86 + .2 * patchy + .1 * fine);
        base = mix(base, vec3(.40, .33, .245), smoothstep(.56, .78, noise(p * .16 + 40.)) * .55);      // gravel
        float steep = 1. - n.y;
        float strata = noise(vec2(v_world.y * 5., p.x * .1)) * .5 + noise(vec2(v_world.y * 13., p.y * .1)) * .5;
        base = mix(base, vec3(.56, .45, .31) * (.62 + .6 * strata), smoothstep(.02, .12, steep));      // the rock of the plateau
        n = normalize(n + vec3(ripple * .10 + (patchy - .5) * .2, 0., ripple * .13 + (fine - .5) * .3));
    } else if (kind == 16) {                           // stone, seen from far
        base *= .84 + .26 * noise(v_world.xy * 6. + v_world.z * 5.);
        glowing += base * vec3(1., .6, .28) * dark * .10;
    } else if (kind == 18) {
        base = vec3(.09, .085, .08);
    } else if (kind == 19) {                           // railing of a balcony
        float along = (v_size.x > v_size.z ? v_local.x * v_size.x : v_local.z * v_size.z) * 26., w = fwidth(along);
        if (v_local.y < .84 && (w > .7 || fract(along) > .3)) discard;
        gloss = .1;
    } else {                                           // concrete, plaster, paving
        base *= .92 + .12 * noise(v_world.xz * 9. + v_world.y * 11.);
        if (n.y > .5 && v_more.w > .5) base *= 1. - .16 * max(stripe(v_world.x * 3., .03), stripe(v_world.z * 3., .03));   // paving
    }
    float shade = lit(n), sun = max(dot(n, u_sun), 0.) * shade;
    vec3 above = mix(mix(vec3(.29, .295, .345), vec3(.30, .36, .46), d), vec3(.036, .043, .062), dark);
    vec3 below = mix(mix(vec3(.25, .185, .13), vec3(.30, .24, .17), d), vec3(.024, .019, .015), dark);
    vec3 around = mix(below, above, n.y * .5 + .5) * open;
    around *= mix(.80, 1., smoothstep(-.05, .28, v_world.y));    // less light close to the ground
    vec3 result = base * (u_sunColor * sun + around);
    if (gloss > 0.) {
        vec3 mirror = reflect(look, n);
        mirror.y = abs(mirror.y);
        float edge = mix(.045, .20, step(800., rough)) + .8 * pow(1. - clamp(dot(-look, n), 0., 1.), 5.);
        result = mix(result, sky(mirror, 0.), gloss * edge);
        result += u_sunColor * pow(max(dot(mirror, u_sun), 0.), rough) * gloss * shade * 3.;
    }
    result *= 1. - .28 * v_more.z;
    result += glowing;
    float far = 1. - exp(-pow(length(v_world - u_eye) * u_fog, 1.7));
    color = vec4(mix(result, sky(normalize(vec3(look.x, .012, look.z)), 0.), far), 1.);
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
    v_tint = vec4(a_tint.rgb, sin(life * 3.1416) * .5);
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
        c = min(c, vec3(6.)) * smoothstep(mix(1.7, .55, u_night), mix(4., 1.5, u_night), bright);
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
uniform float u_time, u_night;
out vec4 color;
void main() {
    vec3 c = texture(u_source, v_uv).rgb + texture(u_bloom, v_uv).rgb * mix(.16, .30, u_night);
    c *= mix(.92, 1.75, smoothstep(.5, 1., u_night));        // the eye gets used to the dark
    c = clamp((c * (2.51 * c + .03)) / (c * (2.43 * c + .59) + .14), 0., 1.);
    c = pow(c, vec3(1. / 2.2));
    vec2 q = v_uv - .5;
    c *= 1. - dot(q, q) * .22;
    c += (fract(sin(dot(gl_FragCoord.xy + u_time, vec2(12.9898, 78.233))) * 43758.5453) - .5) / 110.;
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
        // 32 bits for a point instead of 64: half the memory to move, on every frame
        this.format = gl.getExtension("EXT_color_buffer_float") ? gl.R11F_G11F_B10F : this.wide ? gl.RGBA16F : gl.RGBA8;
        this.compiling = gl.getExtension("KHR_parallel_shader_compile");
        const info = gl.getExtension("WEBGL_debug_renderer_info");
        /** No graphics card: the processor draws everything. */
        this.weak = /swiftshader|llvmpipe|software|basic render/i.test((info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) || "");
        this.phone = window.matchMedia("(pointer: coarse)").matches;
        this.programs = {
            block: this.program(VERTEX, FRAGMENT), depth: this.program(VERTEX, DEPTH), sky: this.program(SCREEN, SKY_FRAGMENT),
            spark: this.program(SPARK_VERTEX, SPARK_FRAGMENT),
            down: this.program(SCREEN, DOWN), up: this.program(SCREEN, UP), final: this.program(SCREEN, FINAL),
        };
        this.shapes = {};
        for (const [name, make] of Object.entries({ ...SHAPES, ...SITE_SHAPES })) {
            this.setShape(name, make());
        }
        this.batches = {};
        this.empty = gl.createVertexArray();
        this.shadowSize = Math.min(this.phone || this.weak ? 1024 : 2048, gl.getParameter(gl.MAX_TEXTURE_SIZE));
        this.shadow = this.shadowTarget();
        this.quality = this.weak ? 0.5 : 1;
        this.turn = 0;
        this.explode = 0;
        this.night = 1;
        this.tint = 1;
        this.time = 0;
        this.reach = 10;
    }

    /** Points and normals of a shape; a block of it is placed, sized and coloured by its batch. */
    setShape(name, data) {
        const gl = this.gl, shape = this.shapes[name] || (this.shapes[name] = { buffer: gl.createBuffer() });
        gl.bindBuffer(gl.ARRAY_BUFFER, shape.buffer);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        shape.count = data.length / 6;
    }

    program(vertex, fragment) {
        const gl = this.gl, id = gl.createProgram();
        for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
            const shader = gl.createShader(type);
            gl.shaderSource(shader, source);
            gl.compileShader(shader);
            gl.attachShader(id, shader);
        }
        gl.linkProgram(id);
        return { id, uniforms: null };
    }

    /** The graphics card translates the programs beside the page, which stays alive meanwhile. True when it is done. */
    prepare() {
        const gl = this.gl, waiting = Object.values(this.programs).filter((p) => !p.uniforms);
        if (this.compiling && waiting.some((p) => !gl.getProgramParameter(p.id, this.compiling.COMPLETION_STATUS_KHR))) {
            return false;
        }
        for (const program of waiting) {
            const { id } = program;
            if (!gl.getProgramParameter(id, gl.LINK_STATUS) && !gl.isContextLost()) {
                throw new Error([gl.getProgramInfoLog(id), ...gl.getAttachedShaders(id).map((s) => gl.getShaderInfoLog(s))].join(" "));
            }
            program.uniforms = {};
            const count = gl.getProgramParameter(id, gl.ACTIVE_UNIFORMS) || 0;
            for (let i = 0; i < count; i++) {
                const { name } = gl.getActiveUniform(id, i);
                program.uniforms[name] = gl.getUniformLocation(id, name);
            }
        }
        return true;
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

    target(width, height) {
        const gl = this.gl, texture = gl.createTexture(), buffer = gl.createFramebuffer();
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.texStorage2D(gl.TEXTURE_2D, 1, this.format, width, height);
        for (const [key, value] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
                                    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) {
            gl.texParameteri(gl.TEXTURE_2D, key, value);
        }
        gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
        return { texture, buffer, width, height };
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
        const wide = this.canvas.clientWidth, high = this.canvas.clientHeight;
        // a large sharp screen has more points than anybody sees in a moving picture: the work has a ceiling
        const most = Math.sqrt((this.phone ? 0.9e6 : 1.7e6) / Math.max(wide * high, 1));
        const ratio = Math.min(window.devicePixelRatio || 1, 1.6, most) * this.quality;
        const width = Math.max(2, Math.round(wide * ratio)), height = Math.max(2, Math.round(high * ratio));
        if (this.targets && this.width === width && this.height === height) {
            return;
        }
        Object.values(this.targets || {}).flat().forEach((t) => this.free(t));
        this.width = this.canvas.width = width;
        this.height = this.canvas.height = height;
        const smooth = { buffer: gl.createFramebuffer(), color: gl.createRenderbuffer(), depth: gl.createRenderbuffer() };
        const samples = Math.min(this.quality < 0.7 ? 2 : 4, gl.getParameter(gl.MAX_SAMPLES));
        gl.bindFramebuffer(gl.FRAMEBUFFER, smooth.buffer);
        for (const [buffer, format, slot] of [[smooth.color, this.format, gl.COLOR_ATTACHMENT0],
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
        this.targets = { smooth: [smooth], flat: [this.target(width, height)], levels };
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    }

    /** Eye and point looked at. ``shift``: the middle of the free part of the picture, -1 to 1. */
    setCamera(eye, target, shift = [0, 0]) {
        const far = this.reach * 44;
        this.eye = eye;
        this.away = Math.hypot(...eye.map((v, i) => v - target[i]));
        this.projection = perspective(0.62, this.width / this.height, 0.25, far, shift[0], shift[1]);
        this.view = multiply(this.projection, lookAt(eye, target));
        this.inverse = invert(this.view);
    }

    /** The sun of Giza: high in the south at noon, low in the west before it sets; then the moon. */
    get sun() {
        const n = this.night, mix = (a, b, t) => a.map((x, i) => x + (b[i] - x) * t);
        if (n < 0.62) {
            const t = Math.min(n / 0.42, 1), down = smooth(0.42, 0.6, n);
            return { dir: heading(218 + t * 46, 50 - t * 39 - down * 9), color: mix([1.72, 1.56, 1.32], [2.3, 1.28, 0.6], t).map((v) => v * (1 - down)) };
        }
        return { dir: heading(238, 40), color: [0.105, 0.135, 0.2].map((v) => v * smooth(0.62, 0.95, n)) };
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

    render({ shadows }) {
        const gl = this.gl;
        const { dir, color } = this.sun;
        const common = { u_time: this.time, u_explode: this.explode, u_night: this.night, u_sun: dir, u_sunColor: color, u_tint: this.tint, u_metre: this.reach / 150,
                         u_fog: 0.045 / Math.max(this.reach, this.away * 0.3) };
        const size = this.reach * 1.25;
        const from = dir.map((v) => v * this.reach * 3);
        const light = multiply(orthographic(size, 0.1, this.reach * 6), lookAt(from, [0, 0, 0]));
        gl.enable(gl.DEPTH_TEST);
        gl.enable(gl.CULL_FACE);
        gl.depthMask(true);
        gl.disable(gl.BLEND);
        // the shadows change slowly: a new map every third picture, or when the sun or the storeys move
        const shape = `${this.night} ${this.explode} ${this.reach}`;
        if (shadows && (shape !== this.cast || ++this.turn % 3 === 0)) {
            this.cast = shape;
            gl.bindTexture(gl.TEXTURE_2D, null);
            gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadow.buffer);
            gl.viewport(0, 0, this.shadowSize, this.shadowSize);
            gl.clear(gl.DEPTH_BUFFER_BIT);
            this.use("depth", { ...common, u_view: light, u_light: light });
            this.blocks(["solid"]);
        }
        const map = { texture: this.shadow.texture, unit: 0 };
        const smoothed = this.targets.smooth[0], plain = this.targets.flat[0];
        this.screen(smoothed, true);
        this.use("block", { ...common, u_view: this.view, u_light: light, u_eye: this.eye, u_shadow: map });
        this.blocks(["solid", "far"]);
        gl.depthFunc(gl.LEQUAL);
        this.use("sky", { ...common, u_inverse: this.inverse, u_eye: this.eye });
        this.triangle();
        gl.disable(gl.CULL_FACE);
        // light is added, and hides nothing
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE);
        gl.depthMask(false);
        this.use("block", { ...common, u_view: this.view, u_light: light, u_eye: this.eye, u_shadow: map });
        this.blocks(["light"]);
        if (this.sparks && this.sparks.count) {
            this.use("spark", { ...common, u_view: this.view, u_pixels: this.height * 3.1 });
            gl.bindVertexArray(this.sparks.vao);
            gl.drawArrays(gl.POINTS, 0, this.sparks.count);
        }
        gl.depthMask(true);
        gl.disable(gl.BLEND);
        gl.disable(gl.DEPTH_TEST);
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, smoothed.buffer);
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
        this.use("final", { u_source: { texture: plain.texture, unit: 0 }, u_bloom: { texture: levels[0].texture, unit: 1 }, u_time: this.time % 10, u_night: this.night });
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
