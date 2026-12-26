//! Pure-Rust DDS header parser, BC1 (DXT1) & BC3 (DXT5) block decoder, WoT DXT5nm normal-map
//! RGB reconstruction, 4-color camo palette preview renderer, PNG encoder/decoder, and bounded
//! LRU preview cache.

use std::collections::{HashMap, VecDeque};
use std::fs::{self, File};
use std::io::{Cursor, Read};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone)]
pub struct DdsHeader {
    pub width: u32,
    pub height: u32,
    pub mips: u32,
    pub raw_mipmaps: u32,
    pub fourcc: String,
    pub dxgi_format: Option<u32>,
    pub pf_flags: u32,
    pub rgb_bitcount: u32,
    pub data_offset: usize,
}

impl DdsHeader {
    pub fn encoding_name(&self) -> String {
        if self.fourcc == "DX10" {
            match self.dxgi_format {
                Some(98) => "BC7_UNORM".to_string(),
                Some(99) => "BC7_UNORM_SRGB".to_string(),
                Some(71) => "DXT1".to_string(),
                Some(74) => "DXT3".to_string(),
                Some(77) => "DXT5".to_string(),
                Some(id) => format!("DXGI {id}"),
                None => "DX10".to_string(),
            }
        } else {
            self.fourcc.clone()
        }
    }
}

pub fn calc_dxt_mip_size(width: u32, height: u32, fourcc: &str) -> usize {
    let bw = width.div_ceil(4).max(1) as usize;
    let bh = height.div_ceil(4).max(1) as usize;
    let block_bytes = if fourcc == "DXT1" { 8 } else { 16 };
    bw * bh * block_bytes
}

pub fn parse_dds_header(data: &[u8]) -> Result<DdsHeader, String> {
    if data.len() < 128 {
        return Err(format!("DDS data truncated: only {} bytes", data.len()));
    }
    if &data[..4] != b"DDS " {
        return Err("Invalid DDS magic".into());
    }
    let u32le = |off: usize| -> u32 {
        u32::from_le_bytes([data[off], data[off + 1], data[off + 2], data[off + 3]])
    };
    let size = u32le(4);
    if size != 124 {
        return Err(format!("Invalid DDS dwSize: {size}"));
    }
    let height = u32le(12);
    let width = u32le(16);
    let raw_mipmaps = u32le(28);
    let pf_flags = u32le(80);
    let fourcc = String::from_utf8_lossy(&data[84..88]).into_owned();
    let rgb_bitcount = u32le(88);

    let (dxgi_format, data_offset) = if fourcc == "DX10" && data.len() >= 148 {
        (Some(u32le(128)), 148)
    } else {
        (None, 128)
    };

    Ok(DdsHeader {
        width,
        height,
        mips: raw_mipmaps.max(1),
        raw_mipmaps,
        fourcc,
        dxgi_format,
        pf_flags,
        rgb_bitcount,
        data_offset,
    })
}

pub fn is_normal_preview_entry(entry: &str) -> bool {
    let low = entry.to_ascii_lowercase();
    [
        "_anm_hd.dds",
        "_anm.dds",
        "_nm_hd.dds",
        "_nm.dds",
        "_banm_hd.dds",
        "_banm.dds",
        "_bnm_hd.dds",
        "_bnm.dds",
    ]
    .iter()
    .any(|suf| low.ends_with(suf))
}

#[derive(Debug, Clone)]
pub struct RgbaImage {
    pub width: u32,
    pub height: u32,
    pub data: Vec<u8>,
}

#[inline(always)]
fn rgb565_to_rgb8(c: u16) -> [u8; 3] {
    let r = ((c >> 11) & 0x1F) as u8;
    let g = ((c >> 5) & 0x3F) as u8;
    let b = (c & 0x1F) as u8;
    [(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)]
}

/// Decode BC1 (DXT1) mip0 into RGBA8888.
pub fn decode_bc1(width: u32, height: u32, src: &[u8]) -> Result<RgbaImage, String> {
    let bw = width.div_ceil(4) as usize;
    let bh = height.div_ceil(4) as usize;
    let need = bw * bh * 8;
    if src.len() < need {
        return Err(format!("BC1 buffer truncated: {} < {}", src.len(), need));
    }
    let w = width as usize;
    let h = height as usize;
    let mut out = vec![0u8; w * h * 4];

    for by in 0..bh {
        for bx in 0..bw {
            let block = &src[(by * bw + bx) * 8..];
            let c0 = u16::from_le_bytes([block[0], block[1]]);
            let c1 = u16::from_le_bytes([block[2], block[3]]);
            let rgb0 = rgb565_to_rgb8(c0);
            let rgb1 = rgb565_to_rgb8(c1);
            let mut pal = [[0u8; 4]; 4];
            pal[0] = [rgb0[0], rgb0[1], rgb0[2], 255];
            pal[1] = [rgb1[0], rgb1[1], rgb1[2], 255];
            if c0 > c1 {
                pal[2] = [
                    ((2 * rgb0[0] as u16 + rgb1[0] as u16 + 1) / 3) as u8,
                    ((2 * rgb0[1] as u16 + rgb1[1] as u16 + 1) / 3) as u8,
                    ((2 * rgb0[2] as u16 + rgb1[2] as u16 + 1) / 3) as u8,
                    255,
                ];
                pal[3] = [
                    ((rgb0[0] as u16 + 2 * rgb1[0] as u16 + 1) / 3) as u8,
                    ((rgb0[1] as u16 + 2 * rgb1[1] as u16 + 1) / 3) as u8,
                    ((rgb0[2] as u16 + 2 * rgb1[2] as u16 + 1) / 3) as u8,
                    255,
                ];
            } else {
                pal[2] = [
                    ((rgb0[0] as u16 + rgb1[0] as u16) / 2) as u8,
                    ((rgb0[1] as u16 + rgb1[1] as u16) / 2) as u8,
                    ((rgb0[2] as u16 + rgb1[2] as u16) / 2) as u8,
                    255,
                ];
                pal[3] = [0, 0, 0, 0];
            }
            let bits = u32::from_le_bytes([block[4], block[5], block[6], block[7]]);
            for py in 0..4 {
                let y = by * 4 + py;
                if y >= h {
                    break;
                }
                for px in 0..4 {
                    let x = bx * 4 + px;
                    if x >= w {
                        break;
                    }
                    let idx = ((bits >> (2 * (py * 4 + px))) & 0x3) as usize;
                    let dst = (y * w + x) * 4;
                    out[dst..dst + 4].copy_from_slice(&pal[idx]);
                }
            }
        }
    }
    Ok(RgbaImage {
        width,
        height,
        data: out,
    })
}

/// Decode BC3 (DXT5) mip0 into RGBA8888 (preserving alpha accurately for DXT5nm and camo masks).
pub fn decode_bc3(width: u32, height: u32, src: &[u8]) -> Result<RgbaImage, String> {
    let bw = width.div_ceil(4) as usize;
    let bh = height.div_ceil(4) as usize;
    let need = bw * bh * 16;
    if src.len() < need {
        return Err(format!("BC3 buffer truncated: {} < {}", src.len(), need));
    }
    let w = width as usize;
    let h = height as usize;
    let mut out = vec![0u8; w * h * 4];

    for by in 0..bh {
        for bx in 0..bw {
            let block = &src[(by * bw + bx) * 16..];
            let a0 = block[0];
            let a1 = block[1];
            let mut apal = [0u8; 8];
            apal[0] = a0;
            apal[1] = a1;
            if a0 > a1 {
                for i in 1..7 {
                    apal[1 + i] = (((7 - i) as u16 * a0 as u16 + i as u16 * a1 as u16 + 3) / 7) as u8;
                }
            } else {
                for i in 1..5 {
                    apal[1 + i] = (((5 - i) as u16 * a0 as u16 + i as u16 * a1 as u16 + 2) / 5) as u8;
                }
                apal[6] = 0;
                apal[7] = 255;
            }
            let abits: u64 = (block[2] as u64)
                | ((block[3] as u64) << 8)
                | ((block[4] as u64) << 16)
                | ((block[5] as u64) << 24)
                | ((block[6] as u64) << 32)
                | ((block[7] as u64) << 40);

            let c0 = u16::from_le_bytes([block[8], block[9]]);
            let c1 = u16::from_le_bytes([block[10], block[11]]);
            let rgb0 = rgb565_to_rgb8(c0);
            let rgb1 = rgb565_to_rgb8(c1);
            let mut cpal = [[0u8; 3]; 4];
            cpal[0] = rgb0;
            cpal[1] = rgb1;
            cpal[2] = [
                ((2 * rgb0[0] as u16 + rgb1[0] as u16 + 1) / 3) as u8,
                ((2 * rgb0[1] as u16 + rgb1[1] as u16 + 1) / 3) as u8,
                ((2 * rgb0[2] as u16 + rgb1[2] as u16 + 1) / 3) as u8,
            ];
            cpal[3] = [
                ((rgb0[0] as u16 + 2 * rgb1[0] as u16 + 1) / 3) as u8,
                ((rgb0[1] as u16 + 2 * rgb1[1] as u16 + 1) / 3) as u8,
                ((rgb0[2] as u16 + 2 * rgb1[2] as u16 + 1) / 3) as u8,
            ];
            let cbits = u32::from_le_bytes([block[12], block[13], block[14], block[15]]);

            for py in 0..4 {
                let y = by * 4 + py;
                if y >= h {
                    break;
                }
                for px in 0..4 {
                    let x = bx * 4 + px;
                    if x >= w {
                        break;
                    }
                    let p = py * 4 + px;
                    let ci = ((cbits >> (2 * p)) & 0x3) as usize;
                    let ai = ((abits >> (3 * p)) & 0x7) as usize;
                    let dst = (y * w + x) * 4;
                    out[dst] = cpal[ci][0];
                    out[dst + 1] = cpal[ci][1];
                    out[dst + 2] = cpal[ci][2];
                    out[dst + 3] = apal[ai];
                }
            }
        }
    }
    Ok(RgbaImage {
        width,
        height,
        data: out,
    })
}

/// Decode BC2 (DXT3) mip0 into RGBA8888.
pub fn decode_bc2(width: u32, height: u32, src: &[u8]) -> Result<RgbaImage, String> {
    let bw = width.div_ceil(4) as usize;
    let bh = height.div_ceil(4) as usize;
    let need = bw * bh * 16;
    if src.len() < need {
        return Err(format!("BC2 buffer truncated: {} < {}", src.len(), need));
    }
    let w = width as usize;
    let h = height as usize;
    let mut out = vec![0u8; w * h * 4];
    for by in 0..bh {
        for bx in 0..bw {
            let block = &src[(by * bw + bx) * 16..];
            let c0 = u16::from_le_bytes([block[8], block[9]]);
            let c1 = u16::from_le_bytes([block[10], block[11]]);
            let rgb0 = rgb565_to_rgb8(c0);
            let rgb1 = rgb565_to_rgb8(c1);
            let cpal = [
                rgb0,
                rgb1,
                [
                    ((2 * rgb0[0] as u16 + rgb1[0] as u16 + 1) / 3) as u8,
                    ((2 * rgb0[1] as u16 + rgb1[1] as u16 + 1) / 3) as u8,
                    ((2 * rgb0[2] as u16 + rgb1[2] as u16 + 1) / 3) as u8,
                ],
                [
                    ((rgb0[0] as u16 + 2 * rgb1[0] as u16 + 1) / 3) as u8,
                    ((rgb0[1] as u16 + 2 * rgb1[1] as u16 + 1) / 3) as u8,
                    ((rgb0[2] as u16 + 2 * rgb1[2] as u16 + 1) / 3) as u8,
                ],
            ];
            let cbits = u32::from_le_bytes([block[12], block[13], block[14], block[15]]);
            for py in 0..4 {
                let y = by * 4 + py;
                if y >= h {
                    break;
                }
                let arow = u16::from_le_bytes([block[py * 2], block[py * 2 + 1]]);
                for px in 0..4 {
                    let x = bx * 4 + px;
                    if x >= w {
                        break;
                    }
                    let p = py * 4 + px;
                    let ci = ((cbits >> (2 * p)) & 0x3) as usize;
                    let a4 = ((arow >> (4 * px)) & 0xF) as u8;
                    let dst = (y * w + x) * 4;
                    out[dst] = cpal[ci][0];
                    out[dst + 1] = cpal[ci][1];
                    out[dst + 2] = cpal[ci][2];
                    out[dst + 3] = (a4 << 4) | a4;
                }
            }
        }
    }
    Ok(RgbaImage {
        width,
        height,
        data: out,
    })
}

/// Decode a DDS byte slice (selecting a lower mip when generating small thumbnails for speed!).
pub fn decode_dds(data: &[u8], max_edge: u32) -> Result<RgbaImage, String> {
    decode_level(data, max_edge, None)
}

fn decode_level(data: &[u8], max_edge: u32, mip: Option<u32>) -> Result<RgbaImage, String> {
    let hdr = parse_dds_header(data)?;
    if mip.is_some_and(|level| level >= hdr.mips || level > 13) {
        return Err("Missing DDS mip".into());
    }
    if hdr.width == 0 || hdr.height == 0 {
        return Err("DDS has zero dimensions".into());
    }
    if (hdr.width as u64) * (hdr.height as u64) > 64 * 1024 * 1024 {
        return Err("Texture is too large to preview".into());
    }
    let enc = hdr.encoding_name();
    if matches!(enc.as_str(), "DXT1" | "DXT3" | "DXT5") {
        // Fast path: if DDS has mipmaps, skip down to the smallest mip >= max_edge!
        let mut off = hdr.data_offset;
        let mut w = hdr.width;
        let mut h = hdr.height;
        let mut chosen_off = off;
        let mut chosen_w = w;
        let mut chosen_h = h;
        for level in 0..hdr.mips {
            let sz = calc_dxt_mip_size(w, h, &enc);
            if off + sz > data.len() {
                if mip.is_some() { return Err("Truncated DDS mip".into()); }
                break;
            }
            chosen_off = off;
            chosen_w = w;
            chosen_h = h;
            if mip.map_or(w.max(h) <= max_edge.saturating_mul(2), |n| n == level) {
                break;
            }
            off += sz;
            w = (w / 2).max(1);
            h = (h / 2).max(1);
        }
        let slice = &data[chosen_off..];
        match enc.as_str() {
            "DXT1" => decode_bc1(chosen_w, chosen_h, slice),
            "DXT3" => decode_bc2(chosen_w, chosen_h, slice),
            "DXT5" => decode_bc3(chosen_w, chosen_h, slice),
            _ => unreachable!(),
        }
    } else if mip.unwrap_or(0) > 0 {
        Err("Unsupported mip format".into())
    } else if (hdr.pf_flags & 0x40) != 0 && hdr.rgb_bitcount == 32 {
        let need = (hdr.width as usize) * (hdr.height as usize) * 4;
        if data.len() < hdr.data_offset + need {
            return Err("Uncompressed RGBA DDS truncated".into());
        }
        Ok(RgbaImage {
            width: hdr.width,
            height: hdr.height,
            data: data[hdr.data_offset..hdr.data_offset + need].to_vec(),
        })
    } else {
        Err(format!("Unsupported DDS format for native preview: {enc}"))
    }
}

/// Resize RGBA image preserving aspect ratio so max(w, h) <= max_edge (area-average / bilinear).
pub fn downscale_rgba(img: &RgbaImage, max_edge: u32) -> RgbaImage {
    if img.width <= max_edge && img.height <= max_edge {
        return img.clone();
    }
    let scale = (max_edge as f64) / (img.width.max(img.height) as f64);
    let nw = ((img.width as f64 * scale).round() as u32).max(1);
    let nh = ((img.height as f64 * scale).round() as u32).max(1);
    let mut out = vec![0u8; (nw * nh * 4) as usize];
    let sw = img.width as usize;
    let sh = img.height as usize;

    for y in 0..nh as usize {
        let y0 = (y * sh) / nh as usize;
        let y1 = (((y + 1) * sh) / nh as usize).max(y0 + 1).min(sh);
        for x in 0..nw as usize {
            let x0 = (x * sw) / nw as usize;
            let x1 = (((x + 1) * sw) / nw as usize).max(x0 + 1).min(sw);
            let mut sum = [0u32; 4];
            let mut cnt = 0u32;
            for sy in y0..y1 {
                let row = sy * sw;
                for sx in x0..x1 {
                    let idx = (row + sx) * 4;
                    sum[0] += img.data[idx] as u32;
                    sum[1] += img.data[idx + 1] as u32;
                    sum[2] += img.data[idx + 2] as u32;
                    sum[3] += img.data[idx + 3] as u32;
                    cnt += 1;
                }
            }
            let dst = (y * nw as usize + x) * 4;
            let half = cnt / 2;
            for c in 0..4 {
                out[dst + c] = ((sum[c] + half) / cnt) as u8;
            }
        }
    }
    RgbaImage {
        width: nw,
        height: nh,
        data: out,
    }
}

/// Reconstruct tangent-space RGB normal preview from WoT DXT5nm (X=Alpha, Y=Green).
pub fn reconstruct_dxt5nm_rgb(img: &RgbaImage) -> Vec<u8> {
    let px_count = (img.width as usize) * (img.height as usize);
    let mut rgb = vec![0u8; px_count * 3];
    for i in 0..px_count {
        let g = img.data[i * 4 + 1] as f32 / 255.0;
        let a = img.data[i * 4 + 3] as f32 / 255.0;
        let nx = a * 2.0 - 1.0;
        let ny = g * 2.0 - 1.0;
        let nz = (1.0 - nx * nx - ny * ny).clamp(0.0, 1.0).sqrt();
        rgb[i * 3] = ((nx * 0.5 + 0.5) * 255.0 + 0.5).clamp(0.0, 255.0) as u8;
        rgb[i * 3 + 1] = ((ny * 0.5 + 0.5) * 255.0 + 0.5).clamp(0.0, 255.0) as u8;
        rgb[i * 3 + 2] = ((nz * 0.5 + 0.5) * 255.0 + 0.5).clamp(0.0, 255.0) as u8;
    }
    rgb
}

/// Apply 4-color WoT camo palette to RGBA channel-weight mask, matching `_apply_camo_palette_preview`.
pub fn apply_camo_palette_rgb(img: &RgbaImage, palette: &[[u8; 4]]) -> Vec<u8> {
    let px_count = (img.width as usize) * (img.height as usize);
    let mut rgb = vec![0u8; px_count * 3];
    let base = [42.0f32 / 255.0, 44.0 / 255.0, 41.0 / 255.0];
    let mut c_rgb = [[0.0f32; 3]; 4];
    let mut c_a = [0.0f32; 4];
    for ch in 0..4 {
        let p = palette.get(ch).copied().unwrap_or([0, 0, 0, 0]);
        c_a[ch] = p[3] as f32 / 255.0;
        c_rgb[ch] = [
            (p[0] as f32 / 255.0) * c_a[ch],
            (p[1] as f32 / 255.0) * c_a[ch],
            (p[2] as f32 / 255.0) * c_a[ch],
        ];
    }
    for i in 0..px_count {
        let w = [
            img.data[i * 4] as f32 / 255.0,
            img.data[i * 4 + 1] as f32 / 255.0,
            img.data[i * 4 + 2] as f32 / 255.0,
            img.data[i * 4 + 3] as f32 / 255.0,
        ];
        let alpha = (w[0] * c_a[0] + w[1] * c_a[1] + w[2] * c_a[2] + w[3] * c_a[3]).clamp(0.0, 1.0);
        let inv = 1.0 - alpha;
        for col in 0..3 {
            let camo = w[0] * c_rgb[0][col]
                + w[1] * c_rgb[1][col]
                + w[2] * c_rgb[2][col]
                + w[3] * c_rgb[3][col];
            let v = (base[col] * inv + camo).clamp(0.0, 1.0);
            rgb[i * 3 + col] = (v * 255.0 + 0.5).clamp(0.0, 255.0) as u8;
        }
    }
    rgb
}

pub fn encode_rgb_png(width: u32, height: u32, rgb: &[u8]) -> Result<Vec<u8>, String> {
    encode_png(width, height, png::ColorType::Rgb, rgb)
}

fn encode_png(width: u32, height: u32, color: png::ColorType, pixels: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    {
        let mut encoder = png::Encoder::new(Cursor::new(&mut out), width, height);
        encoder.set_color(color);
        encoder.set_depth(png::BitDepth::Eight);
        encoder.set_compression(png::Compression::Fast);
        let mut writer = encoder.write_header().map_err(|e| e.to_string())?;
        writer.write_image_data(pixels).map_err(|e| e.to_string())?;
    }
    Ok(out)
}

pub fn decode_png_to_rgba(png_bytes: &[u8]) -> Result<RgbaImage, String> {
    let mut decoder = png::Decoder::new(Cursor::new(png_bytes));
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let mut reader = decoder.read_info().map_err(|e| e.to_string())?;
    let mut buf = vec![0u8; reader.output_buffer_size()];
    let info = reader.next_frame(&mut buf).map_err(|e| e.to_string())?;
    let bytes = &buf[..info.buffer_size()];
    let px = (info.width as usize) * (info.height as usize);
    let rgba = match info.color_type {
        png::ColorType::Rgba => bytes.to_vec(),
        png::ColorType::Rgb => {
            let mut out = Vec::with_capacity(px * 4);
            for chunk in bytes.chunks_exact(3) {
                out.extend_from_slice(&[chunk[0], chunk[1], chunk[2], 255]);
            }
            out
        }
        png::ColorType::GrayscaleAlpha => {
            let mut out = Vec::with_capacity(px * 4);
            for chunk in bytes.chunks_exact(2) {
                out.extend_from_slice(&[chunk[0], chunk[0], chunk[0], chunk[1]]);
            }
            out
        }
        png::ColorType::Grayscale => {
            let mut out = Vec::with_capacity(px * 4);
            for &g in bytes {
                out.extend_from_slice(&[g, g, g, 255]);
            }
            out
        }
        other => return Err(format!("Unsupported PNG color type: {other:?}")),
    };
    Ok(RgbaImage {
        width: info.width,
        height: info.height,
        data: rgba,
    })
}

pub fn render_rgba_preview_png(
    img: &RgbaImage,
    thumbnail: bool,
    normal_map: bool,
    palette: &[[u8; 4]],
) -> Result<Vec<u8>, String> {
    let thumb;
    let scaled = if thumbnail {
        thumb = downscale_rgba(img, 112);
        &thumb
    } else {
        img
    };
    let rgb = if palette.len() == 4 {
        apply_camo_palette_rgb(scaled, palette)
    } else if normal_map {
        reconstruct_dxt5nm_rgb(scaled)
    } else {
        let mut out = Vec::with_capacity((scaled.width * scaled.height * 3) as usize);
        for chunk in scaled.data.chunks_exact(4) {
            out.extend_from_slice(&chunk[..3]);
        }
        out
    };
    encode_rgb_png(scaled.width, scaled.height, &rgb)
}

pub fn render_dds_preview_png(
    dds_bytes: &[u8],
    thumbnail: bool,
    normal_map: bool,
    palette: &[[u8; 4]],
) -> Result<Vec<u8>, String> {
    let max_edge = if thumbnail { 112 } else { u32::MAX };
    let rgba = decode_dds(dds_bytes, max_edge)?;
    render_rgba_preview_png(&rgba, thumbnail, normal_map, palette)
}

// ============================================================================
// Bounded LRU Preview & Icon Cache (256 entries max)
// ============================================================================

struct LruBytesCache {
    cap: usize,
    max_bytes: usize,
    bytes: usize,
    map: HashMap<String, Vec<u8>>,
    order: VecDeque<String>,
}

impl LruBytesCache {
    fn new(cap: usize, max_bytes: usize) -> Self {
        Self {
            cap,
            max_bytes,
            bytes: 0,
            map: HashMap::new(),
            order: VecDeque::new(),
        }
    }

    fn get(&mut self, key: &str) -> Option<Vec<u8>> {
        let val = self.map.get(key)?.clone();
        if let Some(pos) = self.order.iter().position(|k| k == key) {
            self.order.remove(pos);
        }
        self.order.push_back(key.to_string());
        Some(val)
    }

    fn put(&mut self, key: String, val: Vec<u8>) {
        if val.len() > self.max_bytes {
            return;
        }
        if let Some(old) = self.map.remove(&key) {
            self.bytes -= old.len();
            self.order.retain(|k| k != &key);
        }
        while self.map.len() >= self.cap || self.bytes + val.len() > self.max_bytes {
            let Some(old) = self.order.pop_front() else { break };
            if let Some(old) = self.map.remove(&old) {
                self.bytes -= old.len();
            }
        }
        self.bytes += val.len();
        self.order.push_back(key.clone());
        self.map.insert(key, val);
    }
}

static PREVIEW_LRU: OnceLock<Mutex<LruBytesCache>> = OnceLock::new();

fn lru() -> &'static Mutex<LruBytesCache> {
    PREVIEW_LRU.get_or_init(|| Mutex::new(LruBytesCache::new(256, usize::MAX)))
}

/// Longest side of the reduced images the comparison viewer shows in Fit view.
pub const FITTED_MAX_EDGE: u32 = 2048;
static FITTED_LRU: OnceLock<Mutex<LruBytesCache>> = OnceLock::new();

fn fitted_lru() -> &'static Mutex<LruBytesCache> {
    FITTED_LRU.get_or_init(|| Mutex::new(LruBytesCache::new(256, 64 * 1024 * 1024)))
}

/// A reduced PNG and the size of the texture it stands for.
pub struct FittedPng {
    pub png: Vec<u8>,
    pub full: (u32, u32),
}

/// Cached values are the full size (two little-endian u32) followed by the PNG.
fn cached_fitted(key: String, render: impl FnOnce() -> Result<FittedPng, String>) -> Result<FittedPng, String> {
    if let Some(hit) = fitted_lru().lock().ok().and_then(|mut g| g.get(&key)) {
        let side = |at: usize| u32::from_le_bytes([hit[at], hit[at + 1], hit[at + 2], hit[at + 3]]);
        return Ok(FittedPng { full: (side(0), side(4)), png: hit[8..].to_vec() });
    }
    let out = render()?;
    if let Ok(mut g) = fitted_lru().lock() {
        let mut val = Vec::with_capacity(8 + out.png.len());
        val.extend_from_slice(&out.full.0.to_le_bytes());
        val.extend_from_slice(&out.full.1.to_le_bytes());
        val.extend_from_slice(&out.png);
        g.put(key, val);
    }
    Ok(out)
}

fn fit_rgba(img: RgbaImage, normal_map: bool, palette: &[[u8; 4]]) -> Result<FittedPng, String> {
    let full = (img.width, img.height);
    let small = if img.width.max(img.height) > FITTED_MAX_EDGE {
        downscale_rgba(&img, FITTED_MAX_EDGE)
    } else {
        img
    };
    Ok(FittedPng { png: render_rgba_preview_png(&small, false, normal_map, palette)?, full })
}

/// Reduced version of a finished PNG in the upscaling cache.
pub fn fitted_png_file(path: &Path, palette: &[[u8; 4]]) -> Result<FittedPng, String> {
    let (sz, mt) = crate::paths::file_stat_token(path).ok_or_else(|| "Preview file not found".to_string())?;
    cached_fitted(format!("png|{}|{sz}|{mt}|{palette:?}", path.display()), || {
        let raw = fs::read(path).map_err(|e| e.to_string())?;
        let img = decode_png_to_rgba(&raw)?;
        if !palette.is_empty() {
            return fit_rgba(img, false, palette);
        }
        // Full detail serves this file as it is, so the reduced copy keeps its alpha too.
        let full = (img.width, img.height);
        if full.0.max(full.1) <= FITTED_MAX_EDGE {
            return Ok(FittedPng { png: raw, full });
        }
        let small = downscale_rgba(&img, FITTED_MAX_EDGE);
        Ok(FittedPng { png: encode_png(small.width, small.height, png::ColorType::Rgba, &small.data)?, full })
    })
}

/// Read an archive entry (`.png`) with bounded LRU caching keyed by `(archive, entry, mtime)`.
pub fn cached_archive_png(archive_path: &str, entry: &str) -> Result<Vec<u8>, String> {
    let (sz, mt) = crate::paths::file_stat_token(Path::new(archive_path))
        .ok_or_else(|| "Archive not found".to_string())?;
    let key = format!("raw|{archive_path}|{entry}|{sz}|{mt}");
    if let Ok(mut g) = lru().lock() {
        if let Some(hit) = g.get(&key) {
            return Ok(hit);
        }
    }
    let file = File::open(archive_path).map_err(|e| e.to_string())?;
    let mut zip = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    let mut zf = zip.by_name(entry).map_err(|e| e.to_string())?;
    let mut buf = Vec::new();
    zf.read_to_end(&mut buf).map_err(|e| e.to_string())?;
    if let Ok(mut g) = lru().lock() {
        g.put(key, buf.clone());
    }
    Ok(buf)
}

static BC7_TMP_SEQ: AtomicU64 = AtomicU64::new(1);

struct TempDirGuard(PathBuf);
impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn decode_bc7_with_texconv(
    raw: &[u8],
    hdr: &DdsHeader,
    mip: u32,
    texconv_path: &Path,
) -> Result<RgbaImage, String> {
    if !texconv_path.is_file() {
        return Err(format!("Unsupported DDS format for native preview: {} (texconv.exe missing)", hdr.encoding_name()));
    }
    let out_fmt = if hdr.dxgi_format == Some(99) {
        "R8G8B8A8_UNORM_SRGB"
    } else {
        "R8G8B8A8_UNORM"
    };
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = BC7_TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("wotgim_bc7_{}_{}_{}", std::process::id(), nanos, seq));
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let _guard = TempDirGuard(dir.clone());
    let dds_path = dir.join("in.dds");
    fs::write(&dds_path, raw).map_err(|e| e.to_string())?;

    let mut cmd = Command::new(texconv_path);
    cmd.args(["-f", out_fmt, "-ft", "dds"]);
    if mip == 0 {
        cmd.args(["-m", "1"]);
    }
    cmd.args(["-nologo", "-y", "-o"])
        .arg(&dir)
        .arg(&dds_path);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let output = cmd.output().map_err(|e| format!("texconv launch failed: {e}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("texconv failed for BC7 preview: {}", stderr.trim()));
    }
    let decoded = fs::read(&dds_path).map_err(|e| e.to_string())?;
    let dec_hdr = parse_dds_header(&decoded)?;
    if (dec_hdr.pf_flags & 0x40) == 0 || dec_hdr.rgb_bitcount != 32 {
        return Err("Unexpected texconv output format".into());
    }
    let mut w = dec_hdr.width;
    let mut h = dec_hdr.height;
    let mut off = dec_hdr.data_offset;
    for _ in 0..mip {
        if mip >= dec_hdr.mips {
            return Err("Missing DDS mip".into());
        }
        off += (w as usize) * (h as usize) * 4;
        w = (w / 2).max(1);
        h = (h / 2).max(1);
    }
    let need = (w as usize) * (h as usize) * 4;
    if decoded.len() < off + need {
        return Err("Uncompressed DDS mip truncated".into());
    }
    Ok(RgbaImage {
        width: w,
        height: h,
        data: decoded[off..off + need].to_vec(),
    })
}

/// Decode a DDS entry from a `.pkg`/`.wotmod` into PNG bytes (caching thumbnails in the LRU).
pub fn render_archive_dds_png(
    mip: u32,
    archive_path: &str,
    entry: &str,
    thumbnail: bool,
    normal_map: bool,
    palette: &[[u8; 4]],
) -> Result<Vec<u8>, String> {
    render_archive_dds_png_with_texconv(mip, archive_path, entry, thumbnail, normal_map, palette, None)
}

/// Same as `render_archive_dds_png`, with optional `texconv.exe` fallback for BC7 DDS previews.
pub fn render_archive_dds_png_with_texconv(
    mip: u32,
    archive_path: &str,
    entry: &str,
    thumbnail: bool,
    normal_map: bool,
    palette: &[[u8; 4]],
    texconv_path: Option<&Path>,
) -> Result<Vec<u8>, String> {
    let (sz, mt) = crate::paths::file_stat_token(Path::new(archive_path))
        .ok_or_else(|| "Texture archive not found".to_string())?;
    let key = format!(
        "dds|{mip}|{archive_path}|{entry}|{sz}|{mt}|{thumbnail}|{normal_map}|{palette:?}"
    );
    if thumbnail {
        if let Ok(mut g) = lru().lock() {
            if let Some(hit) = g.get(&key) {
                return Ok(hit);
            }
        }
    }
    let max_edge = if thumbnail { 112 } else { u32::MAX };
    let rgba = decode_archive_level(mip, archive_path, entry, max_edge, texconv_path)?;
    let png = render_rgba_preview_png(&rgba, thumbnail, normal_map, palette)?;
    if thumbnail {
        if let Ok(mut g) = lru().lock() {
            g.put(key, png.clone());
        }
    }
    Ok(png)
}

/// Decode one level of an archived texture. Levels below an `_hd` texture live in its plain `.dds`.
fn decode_archive_level(
    mip: u32,
    archive_path: &str,
    entry: &str,
    max_edge: u32,
    texconv_path: Option<&Path>,
) -> Result<RgbaImage, String> {
    let lower;
    let (entry, level) = if mip > 0 && entry.to_ascii_lowercase().ends_with("_hd.dds") {
        lower = format!("{}.dds", &entry[..entry.len() - 7]);
        (lower.as_str(), mip - 1)
    } else {
        (entry, mip)
    };
    let raw = read_archive_entry(archive_path, entry, u64::MAX)?;
    let hdr = parse_dds_header(&raw)?;
    let is_bc7 = hdr.fourcc == "DX10" && matches!(hdr.dxgi_format, Some(98 | 99));
    if is_bc7 {
        let Some(tc) = texconv_path else {
            return Err(format!("Unsupported DDS format for native preview: {}", hdr.encoding_name()));
        };
        decode_bc7_with_texconv(&raw, &hdr, level, tc)
    } else if mip == 0 {
        decode_dds(&raw, max_edge)
    } else {
        decode_level(&raw, u32::MAX, Some(level))
    }
}

fn read_archive_entry(archive_path: &str, entry: &str, limit: u64) -> Result<Vec<u8>, String> {
    let file = File::open(archive_path).map_err(|e| e.to_string())?;
    let mut zip = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    zip.by_name(entry)
        .map_err(|e| e.to_string())?
        .take(limit)
        .read_to_end(&mut raw)
        .map_err(|e| e.to_string())?;
    Ok(raw)
}

/// Reduced version of an archived texture. Uses the texture's own smaller level when it has one,
/// so the large top level is neither decoded nor sent.
pub fn fitted_archive_dds_png(
    mip: u32,
    archive_path: &str,
    entry: &str,
    normal_map: bool,
    palette: &[[u8; 4]],
    texconv_path: Option<&Path>,
) -> Result<FittedPng, String> {
    let (sz, mt) = crate::paths::file_stat_token(Path::new(archive_path))
        .ok_or_else(|| "Texture archive not found".to_string())?;
    let key = format!("dds|{mip}|{archive_path}|{entry}|{sz}|{mt}|{normal_map}|{palette:?}");
    cached_fitted(key, || {
        let top = parse_dds_header(&read_archive_entry(archive_path, entry, 148)?)?;
        let at = |level: u32| ((top.width >> level).max(1), (top.height >> level).max(1));
        let full = at(mip);
        let mut level = mip;
        while at(level).0.max(at(level).1) > FITTED_MAX_EDGE {
            level += 1;
        }
        if level > mip {
            if let Ok(img) = decode_archive_level(level, archive_path, entry, u32::MAX, texconv_path) {
                if (img.width, img.height) == at(level) {
                    return Ok(FittedPng { png: render_rgba_preview_png(&img, false, normal_map, palette)?, full });
                }
            }
        }
        fit_rgba(decode_archive_level(mip, archive_path, entry, u32::MAX, texconv_path)?, normal_map, palette)
    })
}

/// Read DDS `(width, height)` for all `.dds` entries inside a built `.wotmod`.
pub fn archive_dds_dims(archive_path: &Path) -> HashMap<String, (u32, u32)> {
    let mut out = HashMap::new();
    let Ok(file) = File::open(archive_path) else {
        return out;
    };
    let Ok(mut zip) = zip::ZipArchive::new(file) else {
        return out;
    };
    let len = zip.len();
    for i in 0..len {
        let Ok(mut zf) = zip.by_index(i) else {
            continue;
        };
        let name = zf.name().to_string();
        if !name.to_ascii_lowercase().ends_with(".dds") {
            continue;
        }
        let mut buf = [0u8; 128];
        if zf.read_exact(&mut buf).is_ok() {
            if let Ok(hdr) = parse_dds_header(&buf) {
                out.insert(name.to_ascii_lowercase(), (hdr.width, hdr.height));
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_synthetic_dds(fourcc: &[u8; 4], w: u32, h: u32, payload: &[u8]) -> Vec<u8> {
        let mut buf = vec![0u8; 128];
        buf[0..4].copy_from_slice(b"DDS ");
        buf[4..8].copy_from_slice(&124u32.to_le_bytes());
        buf[12..16].copy_from_slice(&h.to_le_bytes());
        buf[16..20].copy_from_slice(&w.to_le_bytes());
        buf[28..32].copy_from_slice(&1u32.to_le_bytes());
        buf[76..80].copy_from_slice(&32u32.to_le_bytes());
        buf[80..84].copy_from_slice(&4u32.to_le_bytes());
        buf[84..88].copy_from_slice(fourcc);
        buf.extend_from_slice(payload);
        buf
    }

    #[test]
    fn exact_mip_checks_dimensions_and_bounds() {
        let mut dds = make_synthetic_dds(b"DXT1", 8, 8, &[0; 40]);
        dds[28..32].copy_from_slice(&2u32.to_le_bytes());
        assert_eq!(decode_level(&dds, u32::MAX, Some(1)).unwrap().width, 4);
        assert!(decode_level(&dds, u32::MAX, Some(2)).is_err());
        dds.pop();
        assert!(decode_level(&dds, u32::MAX, Some(1)).is_err());
    }

    #[test]
    fn byte_limited_cache_drops_the_oldest_images() {
        let mut cache = LruBytesCache::new(8, 10);
        cache.put("a".into(), vec![0; 4]);
        cache.put("b".into(), vec![0; 4]);
        cache.get("a");
        cache.put("c".into(), vec![0; 4]);
        assert!(cache.get("a").is_some() && cache.get("b").is_none() && cache.get("c").is_some());
        cache.put("a".into(), vec![0; 6]);
        assert_eq!(cache.bytes, 10);
        cache.put("huge".into(), vec![0; 11]);
        assert!(cache.get("huge").is_none() && cache.bytes == 10);
    }

    #[test]
    fn fitted_preview_uses_the_smaller_level_and_reports_the_full_size() {
        use std::io::Write;
        let path = std::env::temp_dir().join(format!("wotgim_fitted_{}.wotmod", std::process::id()));
        let mut zip = zip::ZipWriter::new(File::create(&path).unwrap());
        let opts = zip::write::SimpleFileOptions::default().compression_method(zip::CompressionMethod::Stored);
        // Red top level; its plain .dds starts one level down and is blue.
        let block = |c: u16| [c.to_le_bytes(), c.to_le_bytes(), [0; 2], [0; 2]].concat();
        for (name, w, colour) in [("t_hd.dds", 4096u32, 0xF800u16), ("t.dds", 2048, 0x001F), ("alone_hd.dds", 4096, 0xF800)] {
            zip.start_file(name, opts).unwrap();
            zip.write_all(&make_synthetic_dds(b"DXT1", w, w / 512, &block(colour).repeat(w as usize / 2))).unwrap();
        }
        zip.finish().unwrap();
        let archive = path.to_string_lossy();
        for (entry, first_pixel) in [("t_hd.dds", [0, 0, 255]), ("alone_hd.dds", [255, 0, 0])] {
            let out = fitted_archive_dds_png(0, &archive, entry, false, &[], None).unwrap();
            assert_eq!(out.full, (4096, 8));
            let img = decode_png_to_rgba(&out.png).unwrap();
            assert_eq!((img.width, img.height), (2048, 4));
            assert_eq!(img.data[..3], first_pixel);
        }
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn fitted_png_keeps_alpha_like_the_full_file() {
        let path = std::env::temp_dir().join(format!("wotgim_fitted_{}.png", std::process::id()));
        for (width, fitted) in [(4096u32, 2048), (16, 16)] {
            let pixels = [10, 20, 30, 0].repeat(width as usize * 8);
            fs::write(&path, encode_png(width, 8, png::ColorType::Rgba, &pixels).unwrap()).unwrap();
            let out = fitted_png_file(&path, &[]).unwrap();
            let img = decode_png_to_rgba(&out.png).unwrap();
            assert_eq!((out.full, img.width), ((width, 8), fitted));
            assert_eq!(img.data[..4], [10, 20, 30, 0]);
        }
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn full_preview_keeps_top_mip_while_thumbnail_stays_small() {
        let mut dds = make_synthetic_dds(b"DXT1", 8192, 8, &vec![0; 40960]);
        dds[28..32].copy_from_slice(&2u32.to_le_bytes());
        for (thumb, width) in [(false, 8192u32), (true, 112)] {
            let png = render_dds_preview_png(&dds, thumb, false, &[]).unwrap();
            assert_eq!(png[16..20], width.to_be_bytes());
        }
    }

    #[test]
    fn decodes_bc1_and_bc3_dxt5nm_to_valid_png() {
        // 4x4 DXT1 solid white block (c0=0xFFFF, c1=0x0000, all indices=0)
        let dds1 = make_synthetic_dds(b"DXT1", 4, 4, &[0xFF, 0xFF, 0x00, 0x00, 0, 0, 0, 0]);
        let png1 = render_dds_preview_png(&dds1, false, false, &[]).unwrap();
        assert_eq!(&png1[..8], b"\x89PNG\r\n\x1a\n");

        // 4x4 DXT5 flat normal (A=128, G=128 => nx~0, ny~0, nz~1 => blue ~255)
        let mut blk = [0u8; 16];
        blk[0] = 128;
        blk[1] = 128;
        blk[8..10].copy_from_slice(&0x0400u16.to_le_bytes()); // mid-green
        let dds5 = make_synthetic_dds(b"DXT5", 4, 4, &blk);
        let rgba = decode_dds(&dds5, 112).unwrap();
        let rgb = reconstruct_dxt5nm_rgb(&rgba);
        assert!(rgb[2] > 240, "expected blue Z channel near 255, got {}", rgb[2]);
        let png5 = render_dds_preview_png(&dds5, true, true, &[]).unwrap();
        assert_eq!(&png5[..8], b"\x89PNG\r\n\x1a\n");
    }
}
