// Packs WoT's PerFrame (b1) + PerView (b3) + dynamic Dims (b0) into SSR v3.4's 288-byte Cam buffer on GPU
// (zero CPU stall) and enforces Phase 4 camera-cut / zoom-jump history invalidation.
cbuffer Dims : register(b0) {
    float4 fullSize;       // xy = fullW, fullH; zw = 1/fullW, 1/fullH
    float4 halfSize;       // xy = halfW, halfH; zw = 1/halfW, 1/halfH
    float4 tileDims;       // xy = tileW, tileH; zw = coarseW, coarseH
    uint4 flags;           // x = forceReset (1 on first frame / resize / map cut)
};
cbuffer PerFrame : register(b1) {
    float2 jitter : packoffset(c3);
};
cbuffer PerView : register(b3) {
    row_major float4x4 view : packoffset(c0);
    row_major float4x4 previous : packoffset(c20);
    row_major float4x4 projection : packoffset(c28);
    row_major float4x4 worldDirs : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};

RWBuffer<float4> outCam : register(u0);   // 18 float4s = 288 bytes (cbuffer Cam)
RWBuffer<float4> prevState : register(u1); // [0] = prevEye.xyz, prevProjX; [1] = prevCorner0.xyz, valid

[numthreads(1, 1, 1)]
void pack_cam(uint3 id : SV_DispatchThreadID) {
    float4 p0 = prevState[0];
    float4 p1 = prevState[1];
    float projX = projection[0].x;
    float projY = projection[1].y;
    float3 c0 = worldDirs[0].xyz;

    bool valid = (flags.x == 0) && (p1.w > 0.5);
    if (valid) {
        float eyeMove = length(camera - p0.xyz);
        float scaleDelta = abs(projX - p0.w) / max(abs(p0.w), 1e-4);
        float c0Len2 = dot(c0, c0);
        float p1Len2 = dot(p1.xyz, p1.xyz);
        float cornerDelta = (c0Len2 > 1e-12 && p1Len2 > 1e-12)
            ? length(c0 * rsqrt(c0Len2) - p1.xyz * rsqrt(p1Len2))
            : 1.0;
        // Phase 4 camera-cut & zoom-jump guard (eye >= 4m, proj scale >= 10%, corner >= 0.35).
        if (eyeMove >= 4.0 || scaleDelta >= 0.10 || cornerDelta >= 0.35) {
            valid = false;
        }
    }

    prevState[0] = float4(camera, projX);
    prevState[1] = float4(c0, 1.0);

    // corner[0..3]
    outCam[0] = worldDirs[0];
    outCam[1] = worldDirs[1];
    outCam[2] = worldDirs[2];
    outCam[3] = worldDirs[3];
    // eyeFar, jitterScale
    outCam[4] = float4(camera, farPlane);
    outCam[5] = float4(jitter, projX, projY);
    // view (4 rows)
    outCam[6] = view[0];
    outCam[7] = view[1];
    outCam[8] = view[2];
    outCam[9] = view[3];
    // prevProjection (4 rows)
    outCam[10] = previous[0];
    outCam[11] = previous[1];
    outCam[12] = previous[2];
    outCam[13] = previous[3];
    // dynamic dimensions + historyGuard
    outCam[14] = fullSize;
    outCam[15] = halfSize;
    outCam[16] = tileDims;
    outCam[17] = float4(valid ? 1.0 : 0.0, 0.0, 0.0, 0.0);
}
