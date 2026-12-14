/* Link the deployed Native package. Test operations in rotating order on identical inputs. */
#include "internal.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

enum { trials = 51, modes = 5 };
static const char *labels[] = {"scalar","avx2","avx512","avx512-vnni","avx-vnni"};
static uint64_t state = 0x27abb5d1c38e490bULL;
static uint64_t draw(void) {
    state ^= state << 13;
    state ^= state >> 7;
    state ^= state << 17;
    return state;
}
static uint64_t now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ULL + t.tv_nsec;
}
static int compare(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}
static void report(const char *metric, size_t n, int paths, double values[modes][trials]) {
    for (int i = 0; i < paths; ++i) {
        qsort(values[i], trials, sizeof(double), compare);
        printf("%s,%zu,%s,%.5f,%.5f\n",metric,n,labels[i],values[i][trials/2],values[i][(trials*95+99)/100-1]);
    }
}

static int rows(size_t n, int paths) {
    lp_row_fn f[] = {lp_row_d2_scalar, lp_row_d2_avx2, lp_row_d2_avx512};
    double *b = malloc(6*n*sizeof(double)), *out = b+4*n, *expected = out+n;
    double p[4] = {0.125, -0.0625, 0.25, -0.375}, times[modes][trials];
    for (size_t i=0; i<4*n; i++) b[i] = (double)(draw()>>11) * 0x1p-53 - 0.5;
    for (size_t i=0; i<n; i++) {
        double d=0;
        for (size_t k=0; k<4; k++) { double x=p[k]-b[k*n+i]; d+=x*x; }
        expected[i]=d;
    }
    size_t reps = 1 + 262144 / n;
    for (int t=0; t<trials+4; t++) for (int j=0; j<paths; j++) {
        int k = (t+j)%paths;
        memset(out,0xff,n*sizeof(double));
        uint64_t start = now_ns();
        for (size_t r=0; r<reps; ++r) f[k](p,b,b+n,b+2*n,b+3*n,0,n,out);
        uint64_t delta = now_ns()-start;
        if (memcmp(out,expected,n*sizeof(double))) return 1;
        if (t>=4) times[k][t-4] = (double)delta/reps;
    }
    report("squared_distance_row",n,paths,times);
    free(b);
    return 0;
}

static int scans(size_t n, int paths) {
    lp_scan_fn f[] = {lp_scan_scalar, lp_scan_avx2, lp_scan_avx512};
    uint8_t *v = malloc(n*LP_VERTEX_BYTES), key[24];
    memset(key,0x5a,sizeof key);
    double times[modes][trials];
    for (size_t i=0; i<n; i++) {
        lp_id id;
        uint64_t words[] = {draw(),draw()};
        memcpy(&id,words,sizeof id);
        double xyzm[4]={0};
        lp_id_to_xyz(&id,xyzm);
        memcpy(v+i*LP_VERTEX_BYTES,xyzm,sizeof xyzm);
    }
    size_t reps=1+262144/n;
    for (int t=0; t<trials+4; t++) for (int j=0; j<paths; j++) {
        int k=(t+j)%paths;
        if (f[k](v,0,n,v+(n-1)*LP_VERTEX_BYTES) != n-1) return 1;
        size_t found=0;
        uint64_t start=now_ns();
        for (size_t r=0; r<reps; ++r) found+=f[k](v,0,n,key);
        uint64_t delta=now_ns()-start;
        if (found!=n*reps) return 1;
        if (t>=4) times[k][t-4]=(double)delta/reps;
    }
    report("path_scan",n,paths,times);
    free(v);
    return 0;
}

static int dot(int paths) {
    void (*f[])(const int8_t *,const int8_t *,size_t,size_t,size_t,int32_t *) =
        {lp_dot_i8_batch_scalar,lp_dot_i8_batch_avx2,lp_dot_i8_batch_avx512,lp_dot_i8_batch_avx512vnni,lp_dot_i8_batch_avxvnni};
    enum { width=1024, count=512, reps=8 };
    double times[modes][trials];
    int8_t q[width], *b=malloc(width*count);
    int32_t expected[count]={0}, out[count];
    for (int j=0; j<width; ++j) q[j]=(int8_t)draw();
    for (int i=0; i<count*width; ++i) {
        b[i]=(int8_t)draw();
        expected[i/width]+=(int32_t)b[i]*q[i%width];
    }
    for (int t=0; t<trials+4; t++) for (int j=0; j<paths; j++) {
        int k=(t+j)%paths;
        memset(out,0xff,sizeof out);
        uint64_t start=now_ns();
        for (int r=0; r<reps; ++r) f[k](q,b,count,width,width,out);
        uint64_t delta=now_ns()-start;
        if (memcmp(expected,out,sizeof out)) return 1;
        if (t>=4) times[k][t-4]=(double)delta/reps;
    }
    report("int8_dot_batch",count*width,paths,times);
    free(b);
    return 0;
}

int main(void) {
    uint32_t active=lp_cpu_active();
    int paths=(active & LP_CPU_AVX512)?3:(active & LP_CPU_AVX2)?2:1;
    fprintf(stderr,"ISA: %s\n",lp_cpu_describe(active));
    puts("kernel,elements,isa,median_ns,p95_ns");
    if (rows(7,paths) || rows(994,paths) || rows(4096,paths) || rows(65536,paths) ||
        scans(1024,paths) || scans(1000000,paths) || dot((active & LP_CPU_VNNI512) ? ((active & LP_CPU_AVXVNNI) ? 5 : 4) : paths)) {
        fputs("Kernel result differs from reference\n",stderr);
        return 1;
    }
    return 0;
}
