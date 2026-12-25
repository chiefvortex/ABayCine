/* Host harness for cine_find_lib (a7c_fw203.h). Args: <maps text file> <suffix> <bytes per read>.
 * Every other read is interrupted once with -EINTR, as the camera kernel may do. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "a7c_fw203.h"

static FILE *g_maps;
static long g_chunk;
static int g_reads, g_open;

long mock_sc(long nr, const long *a, int n) {
    (void)n;
    switch (nr) {
    case 5:
        if (strcmp((const char *)a[0], "/proc/self/maps") != 0) return -2;
        g_open++;
        return 7;
    case 3:
        if (a[0] != 7) return -9;
        if (g_reads++ % 2 == 0) return -4;
        return (long)fread((void *)a[1], 1, (size_t)(g_chunk < a[2] ? g_chunk : a[2]), g_maps);
    case 6:
        if (a[0] != 7) return -9;
        g_open--;
        return 0;
    }
    fprintf(stderr, "unexpected syscall %ld\n", nr);
    exit(1);
}

int main(int argc, char **argv) {
    if (argc != 4 || !(g_maps = fopen(argv[1], "rb"))) return 2;
    g_chunk = atol(argv[3]);
    uintptr_t lo = 0, hi = 0;
    int found = cine_find_lib(argv[2], &lo, &hi);
    if (g_open != 0) {
        fprintf(stderr, "/proc/self/maps left open\n");
        return 1;
    }
    if (found) printf("1 %08lx %08lx\n", (unsigned long)lo, (unsigned long)hi);
    else printf("0\n");
    return 0;
}
