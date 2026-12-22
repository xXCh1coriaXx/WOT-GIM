// Runs the merge shader on the frozen v3.3 fixtures and saves hits.  quality <defines> <out> <fixtures root> <name>...
#define main legacy_main
#include "../../ssr33/cache-material.cpp"
#undef main

struct Tex { Ptr<ID3D11Texture2D> t;Ptr<ID3D11ShaderResourceView> srv;Ptr<ID3D11RenderTargetView> rtv;Ptr<ID3D11UnorderedAccessView> uav; };
static Tex make(Gpu& g,UINT w,UINT h,int f,UINT bpp,const void* data,UINT bind=D3D11_BIND_SHADER_RESOURCE){
    Tex x;D3D11_TEXTURE2D_DESC d={w,h,1,1,DXGI_FORMAT(f),{1,0},D3D11_USAGE_DEFAULT,bind};
    D3D11_SUBRESOURCE_DATA s={data,w*bpp,0};
    Check(g.dev->CreateTexture2D(&d,data?&s:nullptr,x.t.put()),"tex");
    if(bind&D3D11_BIND_SHADER_RESOURCE)Check(g.dev->CreateShaderResourceView(x.t.get(),nullptr,x.srv.put()),"srv");
    if(bind&D3D11_BIND_RENDER_TARGET)Check(g.dev->CreateRenderTargetView(x.t.get(),nullptr,x.rtv.put()),"rtv");
    if(bind&D3D11_BIND_UNORDERED_ACCESS)Check(g.dev->CreateUnorderedAccessView(x.t.get(),nullptr,x.uav.put()),"uav");
    return x;
}
static UINT rgb11(const float* c){
    auto small=[](float v,int m){ // truncate to a small unsigned float with m mantissa bits
        if(!(v>0))return 0u;int e;float f=frexpf(std::min(v,64000.f),&e);e+=14;
        if(e<=0)return UINT(v*(1<<14)*(1<<m));
        return (UINT(e)<<m)|UINT((f*2-1)*(1<<m));};
    return small(c[0],6)|(small(c[1],6)<<11)|(small(c[2],5)<<22);
}
int main(int argc,char** argv){
    if(argc<5)return 2;
    Gpu g;g.Init();auto c=g.ctx.get();
    fs::path here=fs::path(__FILE__).parent_path(),out=argv[2],root=argv[3];
    std::string defs=argv[1],src,w;
    std::stringstream ds(defs);while(ds>>w){auto e=w.find('=');src+="#define "+w.substr(0,e)+" "+(e==std::string::npos?"1":w.substr(e+1))+"\n";}
    src+="#include \"merge.hlsl\"\n";
    auto name=(here/"wrap.hlsl").string();
    auto pc=g.Compile(src.data(),src.size(),"main","ps_5_0",name.c_str());
    Ptr<ID3D11PixelShader> ps;Check(g.dev->CreatePixelShader(pc.data(),pc.size(),nullptr,ps.put()),"ps");
    auto tc=g.Compile(src.data(),src.size(),"tile","cs_5_0",name.c_str());
    Ptr<ID3D11ComputeShader> tile;Check(g.dev->CreateComputeShader(tc.data(),tc.size(),nullptr,tile.put()),"cs");
    auto rt=D3D11_BIND_RENDER_TARGET;UINT both=rt|D3D11_BIND_SHADER_RESOURCE|D3D11_BIND_UNORDERED_ACCESS;
    auto sc=g.Compile(src.data(),src.size(),"receivers","cs_5_0",name.c_str());
    Ptr<ID3D11ComputeShader> seek;Check(g.dev->CreateComputeShader(sc.data(),sc.size(),nullptr,seek.put()),"cs");
    Tex o0=make(g,1280,720,2,16,nullptr,rt),keep[2]={make(g,1280,720,10,8,nullptr,both),make(g,1280,720,10,8,nullptr,both)};
    auto oc=g.Compile(src.data(),src.size(),"coarse","cs_5_0",name.c_str());
    Ptr<ID3D11ComputeShader> coarse;Check(g.dev->CreateComputeShader(oc.data(),oc.size(),nullptr,coarse.put()),"cs");
    auto kc=g.Compile(src.data(),src.size(),"packet","cs_5_0",name.c_str());
    Ptr<ID3D11ComputeShader> packet;Check(g.dev->CreateComputeShader(kc.data(),kc.size(),nullptr,packet.put()),"cs");
    Tex cross=make(g,640,360,11,8,nullptr,D3D11_BIND_SHADER_RESOURCE|D3D11_BIND_UNORDERED_ACCESS);
    Ptr<ID3D11Texture2D> tt;Ptr<ID3D11ShaderResourceView> tileAll,tile0;Ptr<ID3D11UnorderedAccessView> tu[2];
    D3D11_TEXTURE2D_DESC tdsc={80,48,3,1,DXGI_FORMAT_R32G32_FLOAT,{1,0},D3D11_USAGE_DEFAULT,D3D11_BIND_SHADER_RESOURCE|D3D11_BIND_UNORDERED_ACCESS};
    Check(g.dev->CreateTexture2D(&tdsc,nullptr,tt.put()),"tiles");Check(g.dev->CreateShaderResourceView(tt.get(),nullptr,tileAll.put()),"tiles");
    D3D11_SHADER_RESOURCE_VIEW_DESC t0={};t0.Format=tdsc.Format;t0.ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D;t0.Texture2D={0,1};
    Check(g.dev->CreateShaderResourceView(tt.get(),&t0,tile0.put()),"tiles");
    for(UINT m=0;m<2;m++){D3D11_UNORDERED_ACCESS_VIEW_DESC u={};u.Format=tdsc.Format;u.ViewDimension=D3D11_UAV_DIMENSION_TEXTURE2D;u.Texture2D.MipSlice=m*2;
        Check(g.dev->CreateUnorderedAccessView(tt.get(),&u,tu[m].put()),"tiles");}
    D3D11_BUFFER_DESC bd={224,D3D11_USAGE_DEFAULT,D3D11_BIND_CONSTANT_BUFFER};Ptr<ID3D11Buffer> cam;Check(g.dev->CreateBuffer(&bd,nullptr,cam.put()),"cb");
    for(int a=4;a<argc;a++){
        fs::path dir=root/argv[a];auto params=ReadAll(dir/"params.bin");auto* pf=(float*)params.data();
        bool controlled=((UINT*)pf)[82]>2;float far_=pf[19];
        std::vector<float> cb(pf,pf+40);cb.insert(cb.end(),pf+88,pf+104);
        c->UpdateSubresource(cam.get(),0,nullptr,cb.data(),0,0);
        auto in=ReadAll(dir/"inputs.bin");auto* f=(float*)in.data();
        std::vector<float> hd(N);std::vector<UINT> prev(N);std::vector<UINT16> ssr(4*N);
        std::vector<char> depth=ReadAll(dir/"depth.bin");auto* z=(float*)depth.data();
        if(controlled)for(UINT i=0;i<4*N;i++)z[i]/=far_;
        for(UINT i=0;i<N;i++){
            float r=f[(3*N+i)*4+3];
            hd[i]=r/far_;
            prev[i]=rgb11(f+i*4);
        }
        Tex s=make(g,1280,720,2,16,f+2*N*4),h=make(g,1280,720,41,4,hd.data()),d=make(g,2560,1440,41,4,z);
        auto nb=ReadAll(dir/"normal.bin"),hb=ReadAll(dir/"hdr.bin");
        Tex n=make(g,2560,1440,87,4,nb.data());
        Tex col=make(g,1280,720,26,4,prev.data());
        Tex full=make(g,2560,1440,26,4,hb.data());
        ID3D11ShaderResourceView* sv[]={s.srv.get(),h.srv.get(),d.srv.get(),n.srv.get(),col.srv.get(),nullptr},*none[6]={};
        c->CSSetConstantBuffers(7,1,&cam.p);c->CSSetSamplers(0,1,&g.linear.p);c->PSSetConstantBuffers(7,1,&cam.p);
        c->CSSetShaderResources(0,6,sv);c->CSSetUnorderedAccessViews(0,1,&tu[0].p,nullptr);c->CSSetShader(tile.get(),nullptr,0);c->Dispatch(80,45,1);
        ID3D11UnorderedAccessView* nu=nullptr;c->CSSetUnorderedAccessViews(0,1,&nu,nullptr);
        c->CSSetShaderResources(5,1,&tile0.p);c->CSSetUnorderedAccessViews(0,1,&tu[1].p,nullptr);c->CSSetShader(coarse.get(),nullptr,0);c->Dispatch(5,3,1);
        c->CSSetUnorderedAccessViews(0,1,&nu,nullptr);c->CSSetShaderResources(0,6,none);
        sv[5]=tileAll.get();
        {c->CSSetShaderResources(0,6,sv);c->CSSetUnorderedAccessViews(0,1,&cross.uav.p,nullptr);c->CSSetShader(packet.get(),nullptr,0);c->Dispatch(80,45,1);
            c->CSSetUnorderedAccessViews(0,1,&nu,nullptr);}
        // Fixtures are consecutive frames where they name a source. Everything else starts without history.
        const float zero[4]={};if(!((UINT*)pf)[83])c->ClearRenderTargetView(keep[!(a&1)].rtv.get(),zero);
        Tex direct=make(g,1280,720,2,16,f+N*4);
        ID3D11ShaderResourceView *more[]={col.srv.get(),nullptr,cross.srv.get(),full.srv.get(),keep[!(a&1)].srv.get(),direct.srv.get()},*off[6]={};
        c->CSSetShaderResources(4,6,more);c->CSSetUnorderedAccessViews(0,1,&keep[a&1].uav.p,nullptr);c->CSSetShader(seek.get(),nullptr,0);c->Dispatch(160,90,1);
        c->CSSetUnorderedAccessViews(0,1,&nu,nullptr);c->CSSetShaderResources(0,6,none);c->CSSetShaderResources(4,6,off);
        c->PSSetShaderResources(0,6,sv);c->PSSetShaderResources(10,1,&keep[a&1].srv.p);
        c->OMSetRenderTargets(1,&o0.rtv.p,nullptr);
        D3D11_VIEWPORT vp={0,0,1280,720,0,1};c->RSSetViewports(1,&vp);c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        c->VSSetShader(g.vs.get(),nullptr,0);c->PSSetSamplers(0,1,&g.linear.p);c->PSSetShader(ps.get(),nullptr,0);c->Draw(3,0);c->PSSetShaderResources(0,6,none);c->PSSetShaderResources(10,1,&none[0]);c->OMSetRenderTargets(0,nullptr,nullptr);
        fs::path to=out/argv[a];fs::create_directories(to);
        struct {Tex* t;UINT bpp;const char* n;} saves[]={{&keep[a&1],8,"hits.bin"},{&o0,16,"merge.bin"}};
        for(auto& v:saves){
            D3D11_TEXTURE2D_DESC td;v.t->t->GetDesc(&td);td.Usage=D3D11_USAGE_STAGING;td.BindFlags=0;td.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
            Ptr<ID3D11Texture2D> st;Check(g.dev->CreateTexture2D(&td,nullptr,st.put()),"st");c->CopyResource(st.get(),v.t->t.get());
            D3D11_MAPPED_SUBRESOURCE m;Check(c->Map(st.get(),0,D3D11_MAP_READ,0,&m),"map");
            std::ofstream file(to/v.n,std::ios::binary);for(UINT y=0;y<720;y++)file.write((char*)m.pData+y*m.RowPitch,1280*v.bpp);
            c->Unmap(st.get(),0);
        }
    }
}
