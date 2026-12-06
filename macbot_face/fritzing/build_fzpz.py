"""Generates photorealistic (Adafruit-grade) Fritzing .fzpz parts for the
Waveshare ESP32-S3-LCD-1.47B (18-pin, 2.54mm pitch, 15.24mm / 6-hole row spacing):

1. Waveshare-ESP32-S3-LCD-1.47B-Front-LCD.fzpz       (Front face with 1.47" IPS display)
2. Waveshare-ESP32-S3-LCD-1.47B-Back-Components.fzpz (Back face with ESP32-S3, Flash, TF, antenna, SMDs)
"""

from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from pathlib import Path

# Exact pinout verified directly from the physical Waveshare ESP32-S3-LCD-1.47B macro photo
# Back view (USB-C on RIGHT, red antenna on LEFT):
#   Top row (y=60):    6, 5, 4, 3, 2, 0, 3V3, G, VBUS
#   Bottom row (y=660): 7, 8, 9, 10, 11, G, BAT, RXD, TXD
# Front LCD view (flipped top <-> bottom keeping USB-C on RIGHT):
#   Top row (y=60):    7, 8, 9, 10, 11, G, BAT, RXD, TXD
#   Bottom row (y=660): 6, 5, 4, 3, 2, 0, 3V3, G, VBUS

ROW_AMP_SIDE = [
    (0, "GPIO7", "7", "GPIO7 (Digital IO / AMP_BCLK)"),
    (1, "GPIO8", "8", "GPIO8 (Digital IO / AMP_LRC)"),
    (2, "GPIO9", "9", "GPIO9 (Digital IO / AMP_DIN)"),
    (3, "GPIO10", "10", "GPIO10 (Digital IO)"),
    (4, "GPIO11", "11", "GPIO11 (Digital IO)"),
    (5, "GND", "G", "Ground (Battery side)"),
    (6, "BAT", "BAT", "LiPo Battery Positive (3.7V / 4.2V)"),
    (7, "RXD", "RXD", "UART0 RX (GPIO44)"),
    (8, "TXD", "TXD", "UART0 TX (GPIO43)"),
]

ROW_MIC_SIDE = [
    (9, "GPIO6", "6", "GPIO6 (Digital IO / MIC_SD)"),
    (10, "GPIO5", "5", "GPIO5 (Digital IO / MIC_WS)"),
    (11, "GPIO4", "4", "GPIO4 (Digital IO / MIC_SCK)"),
    (12, "GPIO3", "3", "GPIO3 (Digital IO)"),
    (13, "GPIO2", "2", "GPIO2 (Digital IO)"),
    (14, "GPIO0", "0", "GPIO0 (BOOT button)"),
    (15, "3V3", "3V3", "3.3V Regulated Power Output (max 800mA)"),
    (16, "GND", "G", "Ground (USB side)"),
    (17, "VBUS", "VBUS", "USB 5V Power Input/Output"),
]

ALL_PINS = ROW_AMP_SIDE + ROW_MIC_SIDE


def smd_cap(x: int, y: int, horiz: bool = True) -> str:
    """Renders a realistic 0402 ceramic MLCC capacitor (tan body + silver end-caps)."""
    if horiz:
        return (
            f'    <rect x="{x}" y="{y}" width="34" height="18" rx="2" fill="#d0d5dc"/>\n'
            f'    <rect x="{x + 8}" y="{y}" width="18" height="18" fill="#b4854c"/>\n'
            f'    <rect x="{x + 8}" y="{y + 2}" width="18" height="5" fill="#cca068" opacity="0.7"/>'
        )
    return (
        f'    <rect x="{x}" y="{y}" width="18" height="34" rx="2" fill="#d0d5dc"/>\n'
        f'    <rect x="{x}" y="{y + 8}" width="18" height="18" fill="#b4854c"/>\n'
        f'    <rect x="{x + 2}" y="{y + 8}" width="5" height="18" fill="#cca068" opacity="0.7"/>'
    )


def smd_res(x: int, y: int, horiz: bool = True) -> str:
    """Renders a realistic 0402 thick-film resistor (charcoal body + silver end-caps)."""
    if horiz:
        return (
            f'    <rect x="{x}" y="{y}" width="34" height="18" rx="2" fill="#cfd4db"/>\n'
            f'    <rect x="{x + 7}" y="{y}" width="20" height="18" fill="#202328"/>\n'
            f'    <rect x="{x + 9}" y="{y + 3}" width="16" height="4" fill="#3a3f47"/>'
        )
    return (
        f'    <rect x="{x}" y="{y}" width="18" height="34" rx="2" fill="#cfd4db"/>\n'
        f'    <rect x="{x}" y="{y + 7}" width="18" height="20" fill="#202328"/>\n'
        f'    <rect x="{x + 3}" y="{y + 9}" width="4" height="16" fill="#3a3f47"/>'
    )


def gold_mounting_hole(cx: int, cy: int) -> str:
    return (
        f'    <circle cx="{cx}" cy="{cy}" r="54" fill="#b88e2f"/>\n'
        f'    <circle cx="{cx}" cy="{cy}" r="49" fill="#dfc067"/>\n'
        f'    <circle cx="{cx}" cy="{cy}" r="36" fill="#9c7824"/>\n'
        f'    <circle cx="{cx}" cy="{cy}" r="30" fill="#0d0f12"/>'
    )


def gold_header_pin(cid: int, cx: int, cy: int) -> str:
    """ENIG gold-plated 0.1in through-hole pad (exact connector ID for Fritzing)."""
    return (
        f'    <circle cx="{cx}" cy="{cy}" r="39" fill="#c79f3e"/>\n'
        f'    <circle id="connector{cid}pin" cx="{cx}" cy="{cy}" r="31" fill="#101215" stroke="#ebd07a" stroke-width="11"/>'
    )


def usb_c_connector() -> str:
    return """    <!-- Brushed stainless-steel USB-C receptacle (right edge) -->
    <rect x="1150" y="218" width="280" height="284" rx="20" fill="#8f97a1"/>
    <rect x="1156" y="224" width="268" height="272" rx="16" fill="url(#usbMetal)"/>
    <!-- Specular metallic band -->
    <rect x="1158" y="266" width="262" height="54" fill="#ffffff" opacity="0.28"/>
    <rect x="1158" y="424" width="262" height="28" fill="#000000" opacity="0.16"/>
    <!-- Mechanical side shield tabs & seam cutouts -->
    <rect x="1172" y="214" width="38" height="16" rx="3" fill="#aeb5be" stroke="#6f767f" stroke-width="3"/>
    <rect x="1172" y="490" width="38" height="16" rx="3" fill="#aeb5be" stroke="#6f767f" stroke-width="3"/>
    <rect x="1282" y="214" width="44" height="14" rx="3" fill="#aeb5be" stroke="#6f767f" stroke-width="3"/>
    <rect x="1282" y="492" width="44" height="14" rx="3" fill="#aeb5be" stroke="#6f767f" stroke-width="3"/>
    <path d="M1238,248 L1278,248 L1278,295 L1258,312 L1238,295 Z" fill="#777f89" opacity="0.55"/>
    <path d="M1238,472 L1278,472 L1278,425 L1258,408 L1238,425 Z" fill="#777f89" opacity="0.55"/>
    <!-- Front rolled rim -->
    <rect x="1398" y="226" width="30" height="268" rx="8" fill="#6f7782"/>
    <rect x="1406" y="242" width="16" height="236" rx="6" fill="#414750"/>"""


def side_button(x: int, y: int, top_edge: bool) -> str:
    """Side-mounted micro tactile button (BOOT / RST)."""
    nub_y = y - 16 if top_edge else y + 66
    return f"""    <rect x="{x - 10}" y="{y + 10}" width="18" height="46" rx="2" fill="#d0d5dc"/>
    <rect x="{x + 108}" y="{y + 10}" width="18" height="46" rx="2" fill="#d0d5dc"/>
    <rect x="{x}" y="{y}" width="116" height="66" rx="6" fill="#d7dce2" stroke="#858c96" stroke-width="4"/>
    <rect x="{x + 12}" y="{y + 10}" width="92" height="46" rx="4" fill="#eef1f5"/>
    <rect x="{x + 34}" y="{nub_y}" width="48" height="18" rx="4" fill="#2c3036"/>"""


def build_back_breadboard_svg() -> str:
    top_pins_svg = []
    for idx, (cid, _name, short, _desc) in enumerate(ROW_MIC_SIDE):
        x = 160 + idx * 100
        top_pins_svg.append(
            gold_header_pin(cid, x, 60)
            + f'\n    <text x="{x}" y="132" text-anchor="middle" fill="#eceff3" font-family="Droid Sans, sans-serif" font-size="29" font-weight="bold">{short}</text>'
        )

    bot_pins_svg = []
    for idx, (cid, _name, short, _desc) in enumerate(ROW_AMP_SIDE):
        x = 160 + idx * 100
        bot_pins_svg.append(
            gold_header_pin(cid, x, 660)
            + f'\n    <text x="{x}" y="608" text-anchor="middle" fill="#eceff3" font-family="Droid Sans, sans-serif" font-size="29" font-weight="bold">{short}</text>'
        )

    # 56 tiny QFN leads around ESP32-S3R8 chip (14 per side)
    qfn_leads = []
    for i in range(14):
        offset = 248 + i * 16
        qfn_leads.append(f'    <rect x="{offset}" y="220" width="9" height="12" fill="#c9cfd6"/>')
        qfn_leads.append(f'    <rect x="{offset}" y="484" width="9" height="12" fill="#c9cfd6"/>')
        qfn_leads.append(f'    <rect x="218" y="{offset}" width="12" height="9" fill="#c9cfd6"/>')
        qfn_leads.append(f'    <rect x="486" y="{offset}" width="12" height="9" fill="#c9cfd6"/>')

    # 8 SOIC-8 gull-wing legs on 16MB Flash IC
    flash_legs = []
    for i in range(4):
        fx = 602 + i * 38
        flash_legs.append(f'    <rect x="{fx}" y="232" width="16" height="32" rx="2" fill="#d4d9e0" stroke="#858c96" stroke-width="2"/>')
        flash_legs.append(f'    <rect x="{fx}" y="446" width="16" height="32" rx="2" fill="#d4d9e0" stroke="#858c96" stroke-width="2"/>')

    # Realistic clusters of 0402 SMDs positioned per the macro photo
    smds = [
        # Antenna matching network (near red C3 antenna)
        smd_cap(136, 260, True),
        smd_res(136, 290, True),
        smd_cap(136, 320, True),
        smd_res(136, 382, True),
        # Near GPIO3 / GPIO2 / GPIO0 / 3V3 (top strip)
        smd_res(500, 152, False),
        smd_cap(530, 152, False),
        smd_res(660, 150, True),
        smd_cap(705, 150, True),
        smd_res(750, 150, True),
        smd_cap(795, 150, True),
        # Near GPIO8 / GPIO9 / GPIO10 / GPIO11 / G / BAT (bottom strip)
        smd_res(270, 524, False),
        smd_cap(302, 524, False),
        smd_res(334, 524, False),
        smd_cap(416, 526, True),
        smd_res(460, 526, True),
        smd_cap(504, 526, True),
        smd_res(590, 528, False),
        smd_cap(624, 528, False),
        smd_res(714, 528, True),
        smd_cap(764, 528, True),
        # Vertical resistor array beside Flash & TF slot
        smd_res(816, 240, True),
        smd_res(816, 272, True),
        smd_res(816, 304, True),
        smd_res(816, 336, True),
        smd_res(816, 368, True),
        smd_res(816, 400, True),
    ]

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1.44in" height="0.72in" viewBox="0 0 1440 720">
  <defs>
    <linearGradient id="pcbBack" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1f2227"/>
      <stop offset="50%" stop-color="#15181c"/>
      <stop offset="100%" stop-color="#101215"/>
    </linearGradient>
    <linearGradient id="usbMetal" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#b4bcc5"/>
      <stop offset="28%" stop-color="#e3e7ec"/>
      <stop offset="55%" stop-color="#b8c0c9"/>
      <stop offset="82%" stop-color="#9ca4ae"/>
      <stop offset="100%" stop-color="#c9d0d8"/>
    </linearGradient>
    <linearGradient id="tfMetal" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#a8b0b9"/>
      <stop offset="35%" stop-color="#d7dde4"/>
      <stop offset="70%" stop-color="#b5bdc7"/>
      <stop offset="100%" stop-color="#949ca6"/>
    </linearGradient>
  </defs>
  <g id="breadboard">
    <!-- Matte black Waveshare PCB body -->
    <rect x="8" y="8" width="1364" height="704" rx="76" ry="76" fill="url(#pcbBack)" stroke="#31363e" stroke-width="6"/>
    <!-- Subtle inner PCB edge highlight -->
    <rect x="16" y="16" width="1348" height="688" rx="68" ry="68" fill="none" stroke="#262a31" stroke-width="3"/>

    <!-- Subtle dark copper trace artwork -->
    <path d="M160,60 L160,175 L230,245 M260,60 L260,170 L290,225 M360,60 L360,225 M160,660 L160,550 L230,480 M260,660 L260,550 L290,485 M360,660 L360,485"
          fill="none" stroke="#22262d" stroke-width="8" stroke-linecap="round"/>

    <!-- 4 Gold M2 mounting holes -->
{gold_mounting_hole(78, 122)}
{gold_mounting_hole(78, 598)}
{gold_mounting_hole(1292, 96)}
{gold_mounting_hole(1292, 624)}

    <!-- Red Ceramic 2.4GHz Wi-Fi Chip Antenna (C3) -->
    <rect x="34" y="246" width="66" height="228" rx="6" fill="#d9dee4" stroke="#8d949e" stroke-width="4"/>
    <rect x="40" y="274" width="54" height="172" rx="4" fill="#c92f26"/>
    <rect x="44" y="280" width="14" height="160" rx="2" fill="#e04b41" opacity="0.6"/>
    <text x="67" y="370" text-anchor="middle" fill="#ffffff" font-family="Droid Sans, sans-serif" font-size="28" font-weight="bold">C3</text>
    <text x="122" y="365" fill="#d4d8df" font-family="Droid Sans, sans-serif" font-size="25" font-weight="bold" transform="rotate(-90 122 365)" text-anchor="middle">Waveshare</text>

    <!-- 40MHz Quartz Crystal Oscillator (champagne-gold metal can) -->
    <rect x="292" y="144" width="62" height="52" rx="6" fill="#9a8659" stroke="#d9c698" stroke-width="4"/>
    <rect x="298" y="150" width="50" height="40" rx="4" fill="#c8b482"/>
    <rect x="302" y="154" width="42" height="12" rx="2" fill="#e5d7b0" opacity="0.65"/>

    <!-- SOT-23 IC near GPIO7 (bottom-left) + Schottky Diode near GPIO2 (top) -->
    <rect x="172" y="514" width="52" height="34" rx="3" fill="#23272d" stroke="#3c424b" stroke-width="3"/>
    <rect x="180" y="502" width="10" height="12" fill="#d0d5dc"/>
    <rect x="206" y="502" width="10" height="12" fill="#d0d5dc"/>
    <rect x="193" y="548" width="10" height="12" fill="#d0d5dc"/>

    <rect x="572" y="146" width="68" height="38" rx="4" fill="#23272d" stroke="#3e444e" stroke-width="3"/>
    <rect x="560" y="154" width="12" height="22" fill="#d0d5dc"/>
    <rect x="640" y="154" width="12" height="22" fill="#d0d5dc"/>
    <text x="606" y="172" text-anchor="middle" fill="#8b929c" font-family="Droid Sans, sans-serif" font-size="18">1NC</text>

    <!-- ESP32-S3R8 QFN-56 SoC -->
{chr(10).join(qfn_leads)}
    <rect x="228" y="230" width="260" height="256" rx="8" fill="#1b1e23" stroke="#3d434d" stroke-width="5"/>
    <rect x="240" y="242" width="236" height="232" rx="4" fill="#22262c"/>
    <circle cx="262" cy="264" r="9" fill="#464d58"/>
    <!-- Stylized Espressif emblem -->
    <circle cx="358" cy="316" r="30" fill="none" stroke="#6f7785" stroke-width="5"/>
    <path d="M342,326 A22,22 0 0,1 372,300 M352,334 A14,14 0 0,1 374,316" fill="none" stroke="#6f7785" stroke-width="5" stroke-linecap="round"/>
    <text x="358" y="384" text-anchor="middle" fill="#cfd5dd" font-family="Droid Sans, sans-serif" font-size="30" font-weight="bold">ESP32-S3</text>
    <text x="358" y="418" text-anchor="middle" fill="#8d95a0" font-family="Droid Sans, sans-serif" font-size="22">R8 · 240MHz</text>
    <text x="358" y="446" text-anchor="middle" fill="#6f7680" font-family="Droid Sans, sans-serif" font-size="18">8MB PSRAM</text>

    <!-- 16MB XMC Flash SOIC-8 IC -->
{chr(10).join(flash_legs)}
    <rect x="578" y="262" width="176" height="186" rx="8" fill="#1d2025" stroke="#3c424c" stroke-width="5"/>
    <circle cx="602" cy="286" r="10" fill="#3a404a"/>
    <text x="666" y="346" text-anchor="middle" fill="#b8bfc9" font-family="Droid Sans, sans-serif" font-size="28" font-weight="bold">XMC</text>
    <text x="666" y="382" text-anchor="middle" fill="#828a96" font-family="Droid Sans, sans-serif" font-size="21">25QH128C</text>
    <text x="666" y="410" text-anchor="middle" fill="#6d7580" font-family="Droid Sans, sans-serif" font-size="19">16MB FLASH</text>

    <!-- MicroSD (TF) Stainless Steel Card Cage -->
    <rect x="880" y="182" width="234" height="356" rx="10" fill="url(#tfMetal)" stroke="#7a828c" stroke-width="6"/>
    <rect x="898" y="202" width="198" height="316" rx="6" fill="none" stroke="#eef2f6" stroke-width="3" opacity="0.5"/>
    <rect x="930" y="256" width="134" height="208" rx="6" fill="#9ea6b0" opacity="0.35"/>
    <rect x="1090" y="220" width="24" height="44" rx="3" fill="#707882"/>
    <rect x="1090" y="456" width="24" height="44" rx="3" fill="#707882"/>
    <text x="996" y="370" text-anchor="middle" fill="#4f5660" font-family="Droid Sans, sans-serif" font-size="30" font-weight="bold" transform="rotate(-90 996 370)">microSD</text>

    <!-- SMD Resistors & Capacitors -->
{chr(10).join(smds)}

    <!-- Charge Indicator LED (CHG) -->
    <rect x="1164" y="614" width="38" height="22" rx="3" fill="#d2d7de"/>
    <rect x="1172" y="616" width="22" height="18" rx="2" fill="#f2d675"/>
    <text x="1183" y="602" text-anchor="middle" fill="#cfd4dc" font-family="Droid Sans, sans-serif" font-size="20">CHG</text>

    <!-- USB-C Port -->
{usb_c_connector()}

    <!-- BOOT & RST Tactile Switches -->
{side_button(1038, 28, True)}
    <text x="1096" y="124" text-anchor="middle" fill="#e6e9ee" font-family="Droid Sans, sans-serif" font-size="24" font-weight="bold">BOOT</text>
{side_button(1038, 626, False)}
    <text x="1096" y="612" text-anchor="middle" fill="#e6e9ee" font-family="Droid Sans, sans-serif" font-size="24" font-weight="bold">RST</text>

    <!-- Board Model Silkscreen -->
    <text x="358" y="214" text-anchor="middle" fill="#e6e9ee" font-family="Droid Sans, sans-serif" font-size="24" font-weight="bold">ESP32-S3-LCD-1.47B</text>

    <!-- Top 9 Pins (6, 5, 4, 3, 2, 0, 3V3, G, VBUS) -->
{chr(10).join(top_pins_svg)}

    <!-- Bottom 9 Pins (7, 8, 9, 10, 11, G, BAT, RXD, TXD) -->
{chr(10).join(bot_pins_svg)}
  </g>
</svg>
'''


def build_front_lcd_breadboard_svg() -> str:
    # Front LCD view: flipped vertically from back view (USB-C stays on RIGHT)
    # Top row (y=60):    7, 8, 9, 10, 11, G, BAT, RXD, TXD (ROW_AMP_SIDE)
    # Bottom row (y=660): 6, 5, 4, 3, 2, 0, 3V3, G, VBUS   (ROW_MIC_SIDE)
    top_pins_svg = []
    for idx, (cid, _name, short, _desc) in enumerate(ROW_AMP_SIDE):
        x = 160 + idx * 100
        top_pins_svg.append(
            gold_header_pin(cid, x, 60)
            + f'\n    <text x="{x}" y="122" text-anchor="middle" fill="#cfd5dd" font-family="Droid Sans, sans-serif" font-size="26" font-weight="bold">{short}</text>'
        )

    bot_pins_svg = []
    for idx, (cid, _name, short, _desc) in enumerate(ROW_MIC_SIDE):
        x = 160 + idx * 100
        bot_pins_svg.append(
            gold_header_pin(cid, x, 660)
            + f'\n    <text x="{x}" y="616" text-anchor="middle" fill="#cfd5dd" font-family="Droid Sans, sans-serif" font-size="26" font-weight="bold">{short}</text>'
        )

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1.44in" height="0.72in" viewBox="0 0 1440 720">
  <defs>
    <linearGradient id="pcbFront" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1d2025"/>
      <stop offset="100%" stop-color="#111317"/>
    </linearGradient>
    <linearGradient id="usbMetal" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#b4bcc5"/>
      <stop offset="28%" stop-color="#e3e7ec"/>
      <stop offset="55%" stop-color="#b8c0c9"/>
      <stop offset="82%" stop-color="#9ca4ae"/>
      <stop offset="100%" stop-color="#c9d0d8"/>
    </linearGradient>
    <linearGradient id="lcdGlass" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#121c27"/>
      <stop offset="48%" stop-color="#0b1016"/>
      <stop offset="100%" stop-color="#06080b"/>
    </linearGradient>
    <linearGradient id="fpcAmber" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#a8681f"/>
      <stop offset="50%" stop-color="#d99438"/>
      <stop offset="100%" stop-color="#995b18"/>
    </linearGradient>
  </defs>
  <g id="breadboard">
    <!-- Matte black Waveshare PCB body -->
    <rect x="8" y="8" width="1364" height="704" rx="76" ry="76" fill="url(#pcbFront)" stroke="#31363e" stroke-width="6"/>

    <!-- USB-C protruding slightly behind right edge -->
{usb_c_connector()}

    <!-- Side buttons (RST top-right, BOOT bottom-right on front view) -->
{side_button(1038, 28, True)}
{side_button(1038, 626, False)}

    <!-- 4 Gold M2 mounting holes -->
{gold_mounting_hole(78, 122)}
{gold_mounting_hole(78, 598)}
{gold_mounting_hole(1292, 96)}
{gold_mounting_hole(1292, 624)}

    <!-- Polyimide golden FPC ribbon fold peeking on right edge of LCD -->
    <rect x="1085" y="230" width="95" height="260" rx="8" fill="url(#fpcAmber)" stroke="#7a4812" stroke-width="4"/>
    <line x1="1110" y1="245" x2="1110" y2="475" stroke="#f0be6a" stroke-width="4" opacity="0.45"/>
    <line x1="1126" y1="245" x2="1126" y2="475" stroke="#f0be6a" stroke-width="4" opacity="0.45"/>
    <line x1="1142" y1="245" x2="1142" y2="475" stroke="#f0be6a" stroke-width="4" opacity="0.45"/>

    <!-- 1.47" Rounded-Corner IPS LCD Glass Module -->
    <rect x="132" y="136" width="1028" height="448" rx="64" ry="64" fill="#07080a" stroke="#3c434d" stroke-width="8"/>
    <!-- Inner active 172x320 rounded IPS viewport -->
    <rect x="170" y="164" width="942" height="392" rx="46" ry="46" fill="url(#lcdGlass)" stroke="#1d2835" stroke-width="4"/>

    <!-- Subtle diagonal glass reflection -->
    <path d="M220,166 L540,166 L360,554 L172,554 L172,220 Z" fill="#ffffff" opacity="0.06"/>
    <path d="M590,166 L665,166 L485,554 L410,554 Z" fill="#ffffff" opacity="0.04"/>

    <!-- Minimal crisp IPS display info overlay -->
    <rect x="210" y="200" width="862" height="320" rx="28" fill="none" stroke="#1d9bf0" stroke-width="3" opacity="0.22"/>
    <text x="641" y="344" text-anchor="middle" fill="#67e8f9" font-family="Droid Sans, sans-serif" font-size="52" font-weight="bold" opacity="0.9">ESP32-S3</text>
    <text x="641" y="398" text-anchor="middle" fill="#94a3b8" font-family="Droid Sans, sans-serif" font-size="30">1.47&quot; IPS LCD · 172x320 ST7789</text>
    <text x="641" y="440" text-anchor="middle" fill="#64748b" font-family="Droid Sans, sans-serif" font-size="22">Waveshare ESP32-S3-LCD-1.47B</text>

    <!-- Top 9 Pins (Front view: 7, 8, 9, 10, 11, G, BAT, RXD, TXD) -->
{chr(10).join(top_pins_svg)}

    <!-- Bottom 9 Pins (Front view: 6, 5, 4, 3, 2, 0, 3V3, G, VBUS) -->
{chr(10).join(bot_pins_svg)}
  </g>
</svg>
'''


def build_schematic_svg() -> str:
    lines = []
    for idx, (cid, name, _short, _desc) in enumerate(ROW_MIC_SIDE):
        y = 150 + idx * 100
        lines.append(
            f'    <line id="connector{cid}pin" x1="0" y1="{y}" x2="200" y2="{y}" stroke="#555555" stroke-width="10" stroke-linecap="round"/>\n'
            f'    <rect id="connector{cid}terminal" x="0" y="{y - 5}" width="10" height="10" fill="none"/>\n'
            f'    <text x="225" y="{y + 14}" text-anchor="start" fill="#222222" font-family="Droid Sans, sans-serif" font-size="42">{name}</text>'
        )

    for idx, (cid, name, _short, _desc) in enumerate(ROW_AMP_SIDE):
        y = 150 + idx * 100
        lines.append(
            f'    <line id="connector{cid}pin" x1="1000" y1="{y}" x2="1200" y2="{y}" stroke="#555555" stroke-width="10" stroke-linecap="round"/>\n'
            f'    <rect id="connector{cid}terminal" x="1190" y="{y - 5}" width="10" height="10" fill="none"/>\n'
            f'    <text x="975" y="{y + 14}" text-anchor="end" fill="#222222" font-family="Droid Sans, sans-serif" font-size="42">{name}</text>'
        )

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1.2in" height="1.1in" viewBox="0 0 1200 1100">
  <g id="schematic">
    <rect x="200" y="50" width="800" height="1000" fill="#ffffff" stroke="#000000" stroke-width="12"/>
    <text x="600" y="505" text-anchor="middle" fill="#000000" font-family="Droid Sans, sans-serif" font-size="52" font-weight="bold">ESP32-S3</text>
    <text x="600" y="565" text-anchor="middle" fill="#333333" font-family="Droid Sans, sans-serif" font-size="40">LCD-1.47B</text>
    <text x="600" y="618" text-anchor="middle" fill="#666666" font-family="Droid Sans, sans-serif" font-size="30">Waveshare (18-pin)</text>
{chr(10).join(lines)}
  </g>
</svg>
'''


def build_pcb_svg(front_view: bool) -> str:
    top_row = ROW_AMP_SIDE if front_view else ROW_MIC_SIDE
    bot_row = ROW_MIC_SIDE if front_view else ROW_AMP_SIDE
    pads = []
    for idx, (cid, _name, _short, _desc) in enumerate(top_row):
        x = 160 + idx * 100
        pads.append(
            f'      <circle id="connector{cid}pin" cx="{x}" cy="60" r="29" fill="none" stroke="#ffbf00" stroke-width="20"/>'
        )
    for idx, (cid, _name, _short, _desc) in enumerate(bot_row):
        x = 160 + idx * 100
        pads.append(
            f'      <circle id="connector{cid}pin" cx="{x}" cy="660" r="29" fill="none" stroke="#ffbf00" stroke-width="20"/>'
        )

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1.44in" height="0.72in" viewBox="0 0 1440 720">
  <g id="silkscreen">
    <rect x="10" y="10" width="1360" height="700" rx="60" ry="60" fill="none" stroke="#ffffff" stroke-width="10"/>
    <text x="700" y="370" text-anchor="middle" fill="#ffffff" font-family="Droid Sans, sans-serif" font-size="42">Waveshare ESP32-S3-LCD-1.47B</text>
  </g>
  <g id="copper1">
    <g id="copper0">
{chr(10).join(pads)}
    </g>
  </g>
</svg>
'''


def build_fzp_xml(module_id: str, base: str, title: str, variant: str, desc_text: str) -> str:
    connectors_xml = []
    for cid, name, _short, desc in ALL_PINS:
        connectors_xml.append(
            f'''    <connector id="connector{cid}" type="male" name="{name}">
      <description>{desc}</description>
      <views>
        <breadboardView>
          <p layer="breadboard" svgId="connector{cid}pin"/>
        </breadboardView>
        <schematicView>
          <p layer="schematic" svgId="connector{cid}pin" terminalId="connector{cid}terminal"/>
        </schematicView>
        <pcbView>
          <p layer="copper0" svgId="connector{cid}pin"/>
          <p layer="copper1" svgId="connector{cid}pin"/>
        </pcbView>
      </views>
    </connector>'''
        )

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<module fritzingVersion="0.9.3b" moduleId="{module_id}">
  <version>2</version>
  <author>thacarv</author>
  <title>{xml_escape(title)}</title>
  <label>ESP32-S3</label>
  <date>2026-12-05</date>
  <tags>
    <tag>ESP32-S3</tag>
    <tag>Waveshare</tag>
    <tag>ESP32-S3-LCD-1.47B</tag>
    <tag>ST7789</tag>
    <tag>Microcontroller</tag>
  </tags>
  <properties>
    <property name="family">Waveshare ESP32-S3-LCD-1.47B</property>
    <property name="variant">{xml_escape(variant)}</property>
    <property name="part number">ESP32-S3-LCD-1.47B</property>
    <property name="pin spacing">0.1in (2.54mm)</property>
    <property name="row spacing">0.6in (15.24mm)</property>
  </properties>
  <description>{xml_escape(desc_text)}</description>
  <views>
    <iconView>
      <layers image="icon/{base}_icon.svg">
        <layer layerId="icon"/>
      </layers>
    </iconView>
    <breadboardView>
      <layers image="breadboard/{base}_breadboard.svg">
        <layer layerId="breadboard"/>
      </layers>
    </breadboardView>
    <schematicView>
      <layers image="schematic/{base}_schematic.svg">
        <layer layerId="schematic"/>
      </layers>
    </schematicView>
    <pcbView>
      <layers image="pcb/{base}_pcb.svg">
        <layer layerId="silkscreen"/>
        <layer layerId="copper0"/>
        <layer layerId="copper1"/>
      </layers>
    </pcbView>
  </views>
  <connectors>
{chr(10).join(connectors_xml)}
  </connectors>
  <buses>
    <bus id="gnd_bus">
      <nodeMember connectorId="connector5"/>
      <nodeMember connectorId="connector16"/>
    </bus>
  </buses>
</module>
'''


def emit_part(
    out_dir: Path,
    filename: str,
    module_id: str,
    base: str,
    title: str,
    variant: str,
    desc_text: str,
    breadboard_svg: str,
    front_view: bool,
) -> None:
    icon_svg = breadboard_svg.replace('<g id="breadboard">', '<g id="icon">', 1)
    schematic_svg = build_schematic_svg()
    pcb_svg = build_pcb_svg(front_view=front_view)
    fzp_xml = build_fzp_xml(module_id, base, title, variant, desc_text)

    for label, content in [
        ("fzp", fzp_xml),
        ("breadboard", breadboard_svg),
        ("icon", icon_svg),
        ("schematic", schematic_svg),
        ("pcb", pcb_svg),
    ]:
        ET.fromstring(content.encode("utf-8"))

    fzpz_path = out_dir / filename
    with zipfile.ZipFile(fzpz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"part.{base}.fzp", fzp_xml)
        zf.writestr(f"svg.icon.{base}_icon.svg", icon_svg)
        zf.writestr(f"svg.breadboard.{base}_breadboard.svg", breadboard_svg)
        zf.writestr(f"svg.schematic.{base}_schematic.svg", schematic_svg)
        zf.writestr(f"svg.pcb.{base}_pcb.svg", pcb_svg)

    # Also save standalone preview SVG for GitHub README!
    preview_dir = out_dir / "previews"
    preview_dir.mkdir(exist_ok=True)
    (preview_dir / f"{base}_preview.svg").write_text(breadboard_svg, encoding="utf-8")

    print(f"[OK] Built {fzpz_path.name} ({fzpz_path.stat().st_size} bytes)")


def main() -> None:
    out_dir = Path(__file__).resolve().parent

    emit_part(
        out_dir=out_dir,
        filename="Waveshare-ESP32-S3-LCD-1.47B-Front-LCD.fzpz",
        module_id="waveshare_esp32s3_lcd147b_front_v2",
        base="waveshare_esp32s3_lcd147b_front_2",
        title="Waveshare ESP32-S3-LCD-1.47B (Front / LCD)",
        variant="Front View (1.47in IPS LCD)",
        desc_text=(
            "Photorealistic 18-pin (9+9) Fritzing part for the Waveshare ESP32-S3-LCD-1.47B "
            "showing the front 1.47-inch 172x320 IPS LCD glass panel, FPC ribbon, USB-C, "
            "BOOT/RST switches, and exact 2.54mm x 15.24mm grid-aligned gold header pads."
        ),
        breadboard_svg=build_front_lcd_breadboard_svg(),
        front_view=True,
    )

    emit_part(
        out_dir=out_dir,
        filename="Waveshare-ESP32-S3-LCD-1.47B-Back-Components.fzpz",
        module_id="waveshare_esp32s3_lcd147b_back_v2",
        base="waveshare_esp32s3_lcd147b_back_2",
        title="Waveshare ESP32-S3-LCD-1.47B (Back / Components)",
        variant="Back View (Components & Silkscreen)",
        desc_text=(
            "Photorealistic 18-pin (9+9) Fritzing part for the Waveshare ESP32-S3-LCD-1.47B "
            "showing the back component side: ESP32-S3R8 QFN-56, 16MB XMC Flash, MicroSD cage, "
            "red ceramic C3 antenna, crystal oscillator, SMD passives, USB-C, BOOT/RST, and exact pinout."
        ),
        breadboard_svg=build_back_breadboard_svg(),
        front_view=False,
    )


if __name__ == "__main__":
    main()
