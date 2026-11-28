// Cursor trail: when the cursor jumps (not while typing), a short smear in the cursor colour
// slides from the old position to the new one and fades out.
const float DURATION = 0.20;   // seconds
const float OPACITY  = 0.55;

float sdSegment(vec2 p, vec2 a, vec2 b) {
    vec2 pa = p - a, ba = b - a;
    float h = clamp(dot(pa, ba) / max(dot(ba, ba), 1e-4), 0.0, 1.0);
    return length(pa - ba * h);
}

void mainImage(out vec4 fragColor, in vec2 fragCoord) {
    vec4 term = texture(iChannel0, fragCoord / iResolution.xy);
    fragColor = term;
    float t = clamp((iTime - iTimeCursorChange) / DURATION, 0.0, 1.0);
    if (t >= 1.0 || iCursorVisible == 0) return;

    // y is the top edge of the cursor (OpenGL: y up), so the centre is half a height below it
    vec2 cur  = vec2(iCurrentCursor.x  + iCurrentCursor.z  * 0.5, iCurrentCursor.y  - iCurrentCursor.w  * 0.5);
    vec2 prev = vec2(iPreviousCursor.x + iPreviousCursor.z * 0.5, iPreviousCursor.y - iPreviousCursor.w * 0.5);
    if (distance(cur, prev) < iCurrentCursor.w * 1.2) return;     // ordinary typing: no trail

    float e = 1.0 - pow(1.0 - t, 3.0);                            // ease-out
    vec2 tail = mix(prev, cur, e);
    float radius = iCurrentCursor.w * 0.40;
    float d = sdSegment(fragCoord, tail, cur);
    float along = clamp(dot(fragCoord - tail, cur - tail) / max(dot(cur - tail, cur - tail), 1e-4), 0.0, 1.0);
    float a = (1.0 - smoothstep(radius - 1.0, radius + 1.0, d)) * OPACITY * (1.0 - e) * (0.2 + 0.8 * along);
    fragColor = vec4(mix(term.rgb, iCurrentCursorColor.rgb, a), max(term.a, a));
}
