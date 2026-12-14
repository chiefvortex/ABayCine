.syntax unified
.thumb

.global cine_event_push_trampoline
.global cine_orig_event_push
.hidden cine_event_push_trampoline
.hidden cine_orig_event_push

@ Hook at libObj.so + 0x008a1894 (_ZN12EventManager4pushEP5Eventb).
@ Reference libObj.so base = 0x05d00000; relocated automatically by SMOD v2 RLC1.
.thumb_func
cine_event_push_trampoline:
    b.w cine_event_push_hook

.thumb_func
cine_orig_event_push:
    push.w {r4, r5, r6, r7, r8, lr}
    sub sp, #0x10
    mov r4, r0
    add r7, sp, #8
    mov r0, r1
    ldr pc, .L_ret_event_push

.align 2
.L_ret_event_push:
    .word 0x05d00000 + 0x008a18a1

.section .note.GNU-stack,"",%progbits
