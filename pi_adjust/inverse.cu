// One independently pivoted complex matrix per frequency, in row-major order.
__device__ double2 divide(double2 a, double2 b) {
    const double d = b.x*b.x + b.y*b.y;
    return make_double2((a.x*b.x+a.y*b.y)/d, (a.y*b.x-a.x*b.y)/d);
}

__device__ double2 eliminate(double2 x, double2 m, double2 y) {
    return make_double2(x.x - (m.x*y.x - m.y*y.y), x.y - (m.y*y.x + m.x*y.y));
}

extern "C" __global__ void invert(double2 *a, double2 *b, int n) {
    const int t = threadIdx.x;
    const int size = n*n;
    a += blockIdx.x * size;
    b += blockIdx.x * size;
    __shared__ double2 row_a[256], row_b[256], factor[256], divisor;
    __shared__ int pivot;
    for (int i=t; i<size; i+=blockDim.x)
        b[i] = make_double2(i % (n+1) == 0, 0);
    __syncthreads();

    for (int k=0; k<n; ++k) {
        if (t == 0) {
            double best = 0;
            pivot = -1;
            for (int r=k; r<n; ++r) {
                const double2 v = a[r*n+k];
                const double d = v.x*v.x + v.y*v.y;
                if (d > best) {
                    best = d;
                    pivot = r;
                    divisor = v;
                }
            }
        }
        __syncthreads();
        if (pivot < 0) {
            if (t == 0) b[0].x = __longlong_as_double(0x7ff8000000000000LL);
            return;
        }
        if (t < n) {
            int i = pivot*n+t;
            row_a[t] = divide(a[i], divisor);
            row_b[t] = divide(b[i], divisor);
            if (pivot != k) {
                a[i] = a[k*n+t];
                b[i] = b[k*n+t];
            }
        }
        __syncthreads();
        if (t < n) factor[t] = a[t*n+k];
        __syncthreads();
        for (int i=t; i<size; i+=blockDim.x) {
            int r = i/n, c = i-r*n;
            if (c >= k) a[i] = r == k ? row_a[c] : eliminate(a[i], factor[r], row_a[c]);
            b[i] = r == k ? row_b[c] : eliminate(b[i], factor[r], row_b[c]);
        }
        __syncthreads();
    }
}
