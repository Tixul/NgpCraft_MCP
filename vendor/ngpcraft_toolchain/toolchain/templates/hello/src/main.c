/*
 * Minimal Neo Geo Pocket Color program: two lines of text drawn with the BIOS font.
 * Build it with:  ngpcraft build <project_folder>
 */

typedef unsigned char  u8;
typedef unsigned short u16;
typedef void __interrupt Isr(void);

/* ------------------------------------------------------------------------------
 * Cartridge header. The BIOS reads it at the very start of the ROM, so these must
 * be the first constants of the first source file.
 * ---------------------------------------------------------------------------- */
extern void main(void);
typedef void (*Entry)(void);

const char  cart_licensed[28] = " LICENSED BY SNK CORPORATION";
const Entry cart_entry        = main;
const short cart_id           = 0;
const short cart_system       = 0x1000;          /* 0x10 = Neo Geo Pocket Color */
const char  cart_title[12]    = "HELLO       ";  /* exactly 12 characters */
const long  cart_reserved[4]  = { 0, 0, 0, 0 };

/* ------------------------------------------------------------------------------
 * Hardware registers used here
 * ---------------------------------------------------------------------------- */
#define WATCHDOG      (*(volatile u8 *)0x006F)   /* must be written regularly */
#define USR_SHUTDOWN  (*(volatile u8 *)0x6F85)   /* set by the BIOS: power button */
#define VECTORS       ((Isr **)0x6FB8)           /* 18 user interrupt vectors */
#define VECTOR_VBLANK 5
#define WIN_X         (*(volatile u8 *)0x8002)
#define WIN_Y         (*(volatile u8 *)0x8003)
#define WIN_W         (*(volatile u8 *)0x8004)
#define WIN_H         (*(volatile u8 *)0x8005)
#define BG_COLOUR     (*(volatile u16 *)0x83E0)
#define PLANE1_PAL    ((volatile u16 *)0x8280)   /* 16 palettes of 4 colours */
#define PLANE1_MAP    ((volatile u16 *)0x9000)   /* 32 x 32 tiles */

/* Each component is cast to u16 BEFORE shifting: like the original compiler, a shift of
 * two small constants is computed on 8 bits, so `(6 & 15) << 8` would give 0. */
#define RGB(r, g, b)  (((u16)(r) & 15) | (((u16)(g) & 15) << 4) | (((u16)(b) & 15) << 8))

/* ------------------------------------------------------------------------------
 * BIOS calls
 * ---------------------------------------------------------------------------- */
static void bios_shutdown(void)
{
    __asm(" ld rw3,0");            /* VECT_SHUTDOWN */
    __asm(" ldf 3");
    __asm(" add w,w");
    __asm(" add w,w");
    __asm(" ld xix,0xfffe00");
    __asm(" ld xix,(xix+w)");
    __asm(" call xix");
}

static void bios_load_font(void)
{
    __asm(" ld ra3,3");
    __asm(" ld rw3,5");            /* VECT_SYSFONTSET: ASCII font in tiles 0..255 */
    __asm(" ldf 3");
    __asm(" add w,w");
    __asm(" add w,w");
    __asm(" ld xix,0xfffe00");
    __asm(" ld xix,(xix+w)");
    __asm(" call xix");
}

/* ------------------------------------------------------------------------------
 * Interrupts
 * ---------------------------------------------------------------------------- */
void __interrupt isr_none(void)
{
}

void __interrupt isr_vblank(void)
{
    WATCHDOG = 0x4E;               /* without this the console resets */
    if (USR_SHUTDOWN) {
        bios_shutdown();
        for (;;) {
        }
    }
}

/* ------------------------------------------------------------------------------
 * Text
 * ---------------------------------------------------------------------------- */
static void print(u8 x, u8 y, u8 palette, const char *text)
{
    volatile u16 *cell = PLANE1_MAP + (u16)y * 32 + x;
    while (*text) {
        *cell++ = (u16)(u8)*text++ | ((u16)palette << 9);
    }
}

void main(void)
{
    u8 i;

    __asm(" di");
    for (i = 0; i < 18; i++) {
        VECTORS[i] = isr_none;
    }
    VECTORS[VECTOR_VBLANK] = isr_vblank;
    __asm(" ei");

    WIN_X = 0;
    WIN_Y = 0;
    WIN_W = 160;
    WIN_H = 152;

    BG_COLOUR = RGB(1, 2, 6);      /* dark blue background */
    bios_load_font();
    PLANE1_PAL[1] = RGB(15, 15, 15);
    PLANE1_PAL[2] = RGB(15, 15, 15);
    PLANE1_PAL[3] = RGB(15, 15, 15);

    print(7, 7, 0, "Hello!");
    print(3, 9, 0, "Neo Geo Pocket");

    for (;;) {
    }
}
