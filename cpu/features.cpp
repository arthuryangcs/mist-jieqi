// Local CPU feature preparation for the two HNN models.
// Links to AB-JChess 2.1, under GPL-3.0-or-later. See upstream notices.
#include "threats.h"
#include "tables.h"
#include <array>
#include <cstdint>
#include <cstring>
#include <algorithm>
using namespace jq;
extern "C" int setup() {
    init_tables(); BB::init(); thr::init(); return thr::DIMS;
}
extern "C" int extract(int n, uint8_t* data, int32_t* features, int32_t* threat, int32_t* bucket, float* post) {
    int maxcount=0;
    for(int i=0;i<n;++i) {
        const uint8_t *b=data+112*i;
        static constexpr int PV[]={943,438,168,190,491,101}; int mat=0; for(int z=0;z<12;++z)mat+=b[91+z]*PV[z%6];
        int nPiece=0,nDark=0,king[2]={-1,-1};
        for(int j=0;j<90;++j) if(b[j]) {
            int t=b[j]&15;
            if (t==1) king[b[j]>>4]=j;
            if(t>=2 && t<7)mat+=PV[t-2]; nPiece++; nDark+=t==8;
        }
        if(king[0]<0||king[1]<0)return -1;
        post[i]=float(935+mat*93/5116)/1024.f*(218-std::min(120,int(b[111])))/176.f;
        bucket[i]=std::min((nPiece-1)/4,7)+8*(nDark!=0);
        uint32_t tuples[thr::MAX_ACTIVE];
        int tCnt=thr::gen_all(b,tuples);
        for(int k=0;k<2;++k) {
            const int p=b[90]^k, m=king[p]%9>4;
            const int kb=2*(p?9-king[p]/9:king[p]/9)+(king[p]%9==4);
            int32_t* f=features+66*(2*i+k);
            int32_t* th=threat+thr::MAX_ACTIVE*(2*i+k);
            std::fill_n(f,66,-1);
            int l=0;
            for(int j=0;j<90;++j) if(b[j]) {
                int tr=p?9-j/9:j/9,tc=m?8-j%9:j%9;
                f[l++]=kb*1440+(8*((b[j]>>4)^p)+(b[j]&15)-1)*90+tr*9+tc;
            }
            int j0=0;
            for(int u=0;u<2;++u) for(int s=0;s<6;++s) {
                int cnt=b[91+(p^u)*6+s];
                for(int j=0;j<cnt;++j) f[36+j0+j]=8640+j0+j;
                j0+=(s==5?5:2);
            }
            int h=0;
            for(int j=0;j<tCnt;++j) {
                int x=thr::index_of(tuples[j],p,m);
                if(x>=0)th[h++]=x;
            }
            maxcount=std::max(h,maxcount);
            std::fill(th+h,th+thr::MAX_ACTIVE,-1);
        }
    }
    return maxcount;
}
