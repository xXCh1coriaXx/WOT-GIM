// Trial only, not for merging. Old (o_*.dxbc) against new (n_*.dxbc) tile + packet + receivers on a made-up half-res
// scene: same picture, and GPU time of the three passes with the clears.
#include "../../bench_adapter.h"
#include <algorithm>
#include <d3d11.h>
#include <cstdio>
#include <vector>
#include <cstdlib>
#include <cstring>
#include <string>
#define C(x) do{HRESULT h=(x);if(FAILED(h)){printf("%s %08lx\n",#x,(unsigned long)h);exit(2);}}while(0)
ID3D11Device*d;ID3D11DeviceContext*c;
std::vector<char> rd(const char*f){FILE*p=fopen(f,"rb");std::vector<char>b(1<<20);b.resize(fread(b.data(),1,b.size(),p));fclose(p);return b;}
ID3D11ComputeShader*cs(const char*f){auto b=rd(f);ID3D11ComputeShader*s;C(d->CreateComputeShader(b.data(),b.size(),0,&s));return s;}
float R(){return rand()/float(RAND_MAX);}
ID3D11Texture2D*tex(UINT w,UINT h,DXGI_FORMAT f,UINT bind,UINT ch,const std::vector<float>*v,UINT mips=1){D3D11_TEXTURE2D_DESC t{w,h,mips,1,f,{1,0},D3D11_USAGE_DEFAULT,bind,0,0};D3D11_SUBRESOURCE_DATA s{v?v->data():0,w*ch*4,0};ID3D11Texture2D*o;C(d->CreateTexture2D(&t,v?&s:0,&o));return o;}
ID3D11ShaderResourceView*srv(ID3D11Resource*r){ID3D11ShaderResourceView*v;C(d->CreateShaderResourceView(r,0,&v));return v;}
ID3D11UnorderedAccessView*uav(ID3D11Resource*r){ID3D11UnorderedAccessView*v;C(d->CreateUnorderedAccessView(r,0,&v));return v;}
std::vector<char> back(ID3D11Resource*r){D3D11_RESOURCE_DIMENSION k;r->GetType(&k);D3D11_MAPPED_SUBRESOURCE m;std::vector<char>o;
 if(k==D3D11_RESOURCE_DIMENSION_BUFFER){D3D11_BUFFER_DESC b;((ID3D11Buffer*)r)->GetDesc(&b);b.Usage=D3D11_USAGE_STAGING;b.BindFlags=0;b.MiscFlags=0;b.CPUAccessFlags=D3D11_CPU_ACCESS_READ;ID3D11Buffer*s;C(d->CreateBuffer(&b,0,&s));c->CopyResource(s,r);C(c->Map(s,0,D3D11_MAP_READ,0,&m));o.assign((char*)m.pData,(char*)m.pData+b.ByteWidth);return o;}
 D3D11_TEXTURE2D_DESC t;((ID3D11Texture2D*)r)->GetDesc(&t);t.Usage=D3D11_USAGE_STAGING;t.BindFlags=0;t.CPUAccessFlags=D3D11_CPU_ACCESS_READ;ID3D11Texture2D*s;C(d->CreateTexture2D(&t,0,&s));c->CopyResource(s,r);C(c->Map(s,0,D3D11_MAP_READ,0,&m));for(UINT y=0;y<t.Height;y++)o.insert(o.end(),(char*)m.pData+y*m.RowPitch,(char*)m.pData+y*m.RowPitch+t.Width*8);return o;}
int cycles=0;
int run(UINT w,UINT h,float share){
 UINT tw=(w+15)/16,th=(h+15)/16,cw=(w+1)/2,ch=(h+1)/2,B=D3D11_BIND_SHADER_RESOURCE,U=D3D11_BIND_UNORDERED_ACCESS;
 std::vector<float> hd(w*h),fd(w*h*4),n4(w*h*16),s4(w*h*4),k4(w*h*4),d4(w*h*4),p4(w*h*4),l4(w*h*16),ph(w*h),ti(tw*th*2);
 for(UINT y=0;y<h;y++)for(UINT x=0;x<w;x++){float z=.0005f+.002f*R();unsigned q=(x/23)*7919+(y/19)*104729;bool wat=(q%1000)<share*1000&&R()<.2f;hd[y*w+x]=wat?-z:z;}
 // A wall 50 m away above a water plane 10 m below the eye, with dry patches.
 for(UINT y=0;y<h;y++)for(UINT x=0;x<w;x++){float vy=.6f-1.2f*(y+.5f)/h;float pl=vy<0?10/-vy/25000:1;bool wat=pl<.002f&&hd[y*w+x]<0;hd[y*w+x]=wat?-pl:.002f;}
 for(UINT y=0;y<2*h;y++)for(UINT x=0;x<2*w;x++){fd[y*2*w+x]=.002f;float*n=&n4[(y*2*w+x)*4];n[0]=.5f;n[1]=.5f;n[2]=0;n[3]=1;}
for(auto&v:s4)v=R()*.9f;for(auto&v:k4)v=0;for(auto&v:d4)v=R()*1.5f-.3f;for(auto&v:p4)v=R();for(auto&v:l4)v=R();for(auto&v:ph)v=.001f;for(UINT i=0;i<tw*th;i++){ti[2*i]=.9f;ti[2*i+1]=.01f;}
 float cam[72]={-1,.6f,1,0, -1,-.6f,1,0, 1,.6f,1,0, 1,-.6f,1,0, 0,10,0,25000, 0,0,1,1.7f, 1,0,0,0,0,1,0,0,0,0,1,0,0,-10,0,1, 1,0,0,0,0,1.7f,0,0,0,0,0,1,.1f,-17,.25f,0, 2.f*w,2.f*h,.5f/w,.5f/h, (float)w,(float)h,1.f/w,1.f/h,(float)tw,(float)th,(float)((tw+3)/4),(float)((th+3)/4),0,0,0,0};
 D3D11_BUFFER_DESC bd{288,D3D11_USAGE_DEFAULT,D3D11_BIND_CONSTANT_BUFFER,0,0,0};D3D11_SUBRESOURCE_DATA sd{cam,0,0};ID3D11Buffer*cb;C(d->CreateBuffer(&bd,&sd,&cb));
 DXGI_FORMAT F4=DXGI_FORMAT_R32G32B32A32_FLOAT,F1=DXGI_FORMAT_R32_FLOAT;
 ID3D11Texture2D*tiles=tex(tw,th,DXGI_FORMAT_R32G32_FLOAT,B|U,2,0,3);for(UINT m=0;m<3;m++)c->UpdateSubresource(tiles,m,0,ti.data(),tw*8,0);
 ID3D11ShaderResourceView*s[13]={srv(tex(w,h,F4,B,4,&s4)),srv(tex(w,h,F1,B,1,&hd)),srv(tex(2*w,2*h,F1,B,1,&fd)),srv(tex(2*w,2*h,F4,B,4,&n4)),srv(tex(w,h,F4,B,4,&p4)),0,0,srv(tex(2*w,2*h,F4,B,4,&l4)),srv(tex(w,h,F4,B,4,&k4)),srv(tex(w,h,F4,B,4,&d4)),srv(tex(w,h,F1,B,1,&ph)),0,0};
 ID3D11SamplerState*sm;D3D11_SAMPLER_DESC q{};q.Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR;q.AddressU=q.AddressV=q.AddressW=D3D11_TEXTURE_ADDRESS_CLAMP;q.MaxLOD=99;C(d->CreateSamplerState(&q,&sm));
 std::vector<char> res[2][3];const UINT args[6]={0,1,1,0,1,1};const float zero[4]={},junk[4]={.5f,.5f,.5f,.5f};
 ID3D11UnorderedAccessView*none[3]={};ID3D11ShaderResourceView*ns[13]={};
 struct V{ID3D11Texture2D*to,*cr,*kp;ID3D11Buffer*lb,*ab;ID3D11ShaderResourceView*lsv,*csv;ID3D11UnorderedAccessView*tu,*luv,*auv,*cu,*ku;ID3D11ComputeShader*t,*p,*r;}v[2];
 s[5]=srv(tiles);
 for(int nw=0;nw<2;nw++){V&o=v[nw];const char*pre=nw?"n_":"o_";auto f=[&](const char*x){return cs((std::string(pre)+x+".dxbc").c_str());};
  o.t=f("tile");o.p=f("packet");o.r=f("receivers");
  o.to=tex(tw,th,DXGI_FORMAT_R32G32_FLOAT,B|U,2,0);o.cr=tex(cw,ch,DXGI_FORMAT_R16G16B16A16_UNORM,B|U,4,0);o.kp=tex(w,h,DXGI_FORMAT_R16G16B16A16_FLOAT,B|U,4,0);
  D3D11_BUFFER_DESC l{tw*th*4,D3D11_USAGE_DEFAULT,B|U,0,0,0};C(d->CreateBuffer(&l,0,&o.lb));
  D3D11_SHADER_RESOURCE_VIEW_DESC ls{};ls.Format=DXGI_FORMAT_R32_UINT;ls.ViewDimension=D3D11_SRV_DIMENSION_BUFFER;ls.Buffer.NumElements=tw*th;C(d->CreateShaderResourceView(o.lb,&ls,&o.lsv));
  D3D11_UNORDERED_ACCESS_VIEW_DESC lu{};lu.Format=DXGI_FORMAT_R32_UINT;lu.ViewDimension=D3D11_UAV_DIMENSION_BUFFER;lu.Buffer.NumElements=tw*th;C(d->CreateUnorderedAccessView(o.lb,&lu,&o.luv));
  D3D11_BUFFER_DESC a{24,D3D11_USAGE_DEFAULT,U,0,D3D11_RESOURCE_MISC_DRAWINDIRECT_ARGS|D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS,0};C(d->CreateBuffer(&a,0,&o.ab));lu.Format=DXGI_FORMAT_R32_TYPELESS;lu.Buffer.NumElements=6;lu.Buffer.Flags=1;C(d->CreateUnorderedAccessView(o.ab,&lu,&o.auv));
  o.tu=uav(o.to);o.cu=uav(o.cr);o.ku=uav(o.kp);o.csv=srv(o.cr);
  c->ClearUnorderedAccessViewFloat(o.cu,junk);c->ClearUnorderedAccessViewFloat(o.ku,junk);}
 c->CSSetConstantBuffers(7,1,&cb);c->CSSetSamplers(0,1,&sm);
 auto pass=[&](int nw){V&o=v[nw];s[6]=0;s[12]=0;c->CSSetShaderResources(0,13,s);
  if(nw)c->UpdateSubresource(o.ab,0,0,args,0,0);
  ID3D11UnorderedAccessView*u[3]={o.tu,nw?o.luv:0,nw?o.auv:0};c->CSSetUnorderedAccessViews(0,3,u,0);c->CSSetShader(o.t,0,0);c->Dispatch(tw,th,1);c->CSSetUnorderedAccessViews(0,3,none,0);
  s[12]=nw?o.lsv:0;c->CSSetShaderResources(0,13,s);
  if(nw)c->ClearUnorderedAccessViewFloat(o.cu,zero);c->CSSetUnorderedAccessViews(0,1,&o.cu,0);c->CSSetShader(o.p,0,0);if(nw)c->DispatchIndirect(o.ab,0);else c->Dispatch((cw+7)/8,(ch+7)/8,1);c->CSSetUnorderedAccessViews(0,1,none,0);
  s[6]=o.csv;c->CSSetShaderResources(0,13,s);
  if(nw)c->ClearUnorderedAccessViewFloat(o.ku,zero);c->CSSetUnorderedAccessViews(0,1,&o.ku,0);c->CSSetShader(o.r,0,0);if(nw)c->DispatchIndirect(o.ab,12);else c->Dispatch((w+7)/8,(h+7)/8,1);c->CSSetUnorderedAccessViews(0,1,none,0);c->CSSetShaderResources(0,13,ns);};
 for(int nw=0;nw<2;nw++){pass(nw);V&o=v[nw];res[nw][0]=back(o.to);res[nw][1]=back(o.cr);res[nw][2]=back(o.kp);}
 {auto A=back(v[1].ab);UINT*z=(UINT*)A.data();auto L=back(v[1].lb);UINT*li=(UINT*)L.data();std::vector<char>seen(tw*th);UINT bad=0;for(UINT i=0;i<z[0];i++)seen[(li[i]&65535)+(li[i]>>16)*tw]++;for(UINT y=0;y<th;y++)for(UINT x=0;x<tw;x++){bool wt=false;for(UINT j=y*16;j<h&&j<y*16+16;j++)for(UINT i=x*16;i<w&&i<x*16+16;i++)wt|=hd[j*w+i]<0;bad+=seen[y*tw+x]!=wt;}printf("%ux%u tiles %u of %u, wrong %u, receivers groups %u\n",w,h,z[0],tw*th,bad,z[3]);if(bad||z[3]!=4*z[0])exit(1);}
 if(cycles){std::vector<double>tm[2];auto q=[&](D3D11_QUERY k){ID3D11Query*x;D3D11_QUERY_DESC e{k,0};C(d->CreateQuery(&e,&x));return x;};
  for(int n=0;n<cycles;n++)for(int k=0;k<2;k++){int nw=(n+k)&1;auto*dj=q(D3D11_QUERY_TIMESTAMP_DISJOINT),*a=q(D3D11_QUERY_TIMESTAMP),*z=q(D3D11_QUERY_TIMESTAMP);c->Begin(dj);pass(nw);c->End(a);for(int i=0;i<8;i++)pass(nw);c->End(z);c->End(dj);c->Flush();
   D3D11_QUERY_DATA_TIMESTAMP_DISJOINT j;UINT64 x,y;while(c->GetData(dj,&j,sizeof j,0)==S_FALSE)Sleep(0);while(c->GetData(a,&x,8,0)==S_FALSE)Sleep(0);while(c->GetData(z,&y,8,0)==S_FALSE)Sleep(0);if(n>9&&!j.Disjoint)tm[nw].push_back((y-x)*125./j.Frequency);dj->Release();a->Release();z->Release();}
  for(int i=0;i<2;i++){std::sort(tm[i].begin(),tm[i].end());printf("  %s %.4f ms  p10 %.4f p90 %.4f\n",i?"new":"old",tm[i][tm[i].size()/2],tm[i][tm[i].size()/10],tm[i][tm[i].size()*9/10]);}}
 int rc=0;const char*nm[3]={"tiles","crossings","receivers"};for(int i=0;i<3;i++){size_t df=0,nz=0;for(size_t k=0;k<res[0][i].size();k+=8){df+=memcmp(&res[0][i][k],&res[1][i][k],8)!=0;long long v;memcpy(&v,&res[0][i][k],8);nz+=v!=0;}printf("  %s: %zu texels, %zu non-zero, %zu differ\n",nm[i],res[0][i].size()/8,nz,df);rc|=df>0;}
 return rc;}
int main(){D3D_FEATURE_LEVEL l=D3D_FEATURE_LEVEL_11_0;C(D3D11CreateDevice(getenv("BENCH_GPU")?PickBenchAdapter():0,getenv("BENCH_GPU")?D3D_DRIVER_TYPE_UNKNOWN:D3D_DRIVER_TYPE_WARP,0,0,&l,1,D3D11_SDK_VERSION,&d,0,&c));int r=0;r|=run(320,180,.3f);r|=run(321,181,.3f);r|=run(320,180,0);r|=run(321,181,1);
 if(getenv("BENCH_GPU")){cycles=90;for(int i=0;i<3;i++)for(float x:{0.f,.1f,.5f,1.f})r|=run(1280,720,x);}
 puts(r?"FAIL":"PASS");return r;}
