ENTRY(_start)
SECTIONS
{
    . = 0x008E0000;
    .text : {
        *(.text.entry)
        *(.text*)
        *(.rodata*)
    }
    .data : {
        *(.data*)
    }
    .bss (NOLOAD) : {
        __bss_start = .;
        *(.bss*)
        *(COMMON)
        __bss_end = .;
    }
}
