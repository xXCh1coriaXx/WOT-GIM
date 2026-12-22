#pragma once
#include <functional>
#include <memory>

struct Image {
    Ptr<ID3D11Texture2D> t;
    Ptr<ID3D11ShaderResourceView> all;
    std::vector<Ptr<ID3D11ShaderResourceView>> srv;
    std::vector<Ptr<ID3D11RenderTargetView>> rtv;
    std::vector<Ptr<ID3D11UnorderedAccessView>> uav;
};
struct ImageDesc {
    bool chain;UINT cube,w,h,mips,slices;DXGI_FORMAT f;
    std::vector<std::tuple<UINT,UINT,std::string>> files;
};
struct Step {
    std::string op,key,dest,source,output,pixel;int event=0;UINT mip=0;float color[4]={};
    D3D11_VIEWPORT vp={};D3D11_PRIMITIVE_TOPOLOGY topo{};
    UINT count=0,instances=0,indexOffset=0,vertexOffset=0,instanceOffset=0;INT baseVertex=0;
    Ptr<ID3D11BlendState> blend;Ptr<ID3D11RasterizerState> raster;Ptr<ID3D11DepthStencilState> ds;UINT ref=0;
    Ptr<ID3D11DepthStencilView> dsv;Ptr<ID3D11Texture2D> dsTex,dsStart;
    Ptr<ID3D11InputLayout> layout;Ptr<ID3D11Buffer> index;DXGI_FORMAT indexFormat{};UINT indexByte=0;
    std::vector<std::tuple<UINT,Ptr<ID3D11Buffer>,UINT,UINT>> vbs;
    Ptr<ID3D11VertexShader> vs;Ptr<ID3D11PixelShader> ps;Ptr<ID3D11HullShader> hs;Ptr<ID3D11DomainShader> ds5;
    struct Bind {
        std::vector<std::pair<UINT,Ptr<ID3D11Buffer>>> cbs;
        std::vector<std::pair<UINT,std::string>> srvs;
        std::vector<std::pair<UINT,Ptr<ID3D11SamplerState>>> samplers;
    } bind[4];   // vertex, pixel, hull, domain
};
static UINT texelBytes(DXGI_FORMAT f){return f==10?8:4;}

struct Chain {
    std::map<std::string,ImageDesc> desc;
    std::map<std::string,Image> external;
    std::map<std::string,std::string> roles;
    Ptr<ID3D11Buffer> camera;
    std::vector<std::unique_ptr<Step>> steps;
    fs::path dir;

    static Ptr<ID3D11Buffer> buffer(Gpu& g,const fs::path& p,UINT bind){
        auto b=ReadAll(p);b.resize((b.size()+15)&~size_t(15));
        D3D11_BUFFER_DESC d={UINT(b.size()),D3D11_USAGE_IMMUTABLE,bind};
        D3D11_SUBRESOURCE_DATA init={b.data(),0,0};Ptr<ID3D11Buffer> out;
        Check(g.dev->CreateBuffer(&d,&init,out.put()),p.string().c_str());return out;
    }
    static Image image(Gpu& g,const ImageDesc& d,const fs::path& dir,bool uav){
        Image im;
        if(d.cube>1){ // volume of that many slices
            D3D11_TEXTURE3D_DESC v={d.w,d.h,d.cube,1,d.f,D3D11_USAGE_IMMUTABLE,D3D11_BIND_SHADER_RESOURCE};
            auto b=ReadAll(dir/std::get<2>(d.files.at(0)));D3D11_SUBRESOURCE_DATA init={b.data(),UINT(b.size()/d.cube/d.h),UINT(b.size()/d.cube)};
            if(d.mips!=1||b.size()%(size_t(d.cube)*d.h)){fprintf(stderr,"volume\n");exit(4);}
            Ptr<ID3D11Texture3D> t;Check(g.dev->CreateTexture3D(&v,&init,t.put()),"volume");
            Check(g.dev->CreateShaderResourceView(t.get(),nullptr,im.all.put()),"volume srv");return im;
        }
        D3D11_TEXTURE2D_DESC t={d.w,d.h,d.mips,d.slices,d.f,{1,0},D3D11_USAGE_DEFAULT,D3D11_BIND_SHADER_RESOURCE,0,
            UINT(d.cube?D3D11_RESOURCE_MISC_TEXTURECUBE:0)};
        if(d.chain)t.BindFlags|=D3D11_BIND_RENDER_TARGET|(uav?D3D11_BIND_UNORDERED_ACCESS:0);
        Check(g.dev->CreateTexture2D(&t,nullptr,im.t.put()),"texture");
        for(auto& [mip,slice,file]:d.files){
            auto b=ReadAll(dir/file);UINT w=std::max(1u,d.w>>mip),h=std::max(1u,d.h>>mip);
            bool bc=d.f>=70&&d.f<=99&&d.f!=87;UINT rows=bc?(h+3)/4:h;
            if(b.size()%rows){fprintf(stderr,"size %s\n",file.c_str());exit(4);}
            g.ctx->UpdateSubresource(im.t.get(),D3D11CalcSubresource(mip,slice,d.mips),nullptr,b.data(),UINT(b.size()/rows),0);
        }
        Check(g.dev->CreateShaderResourceView(im.t.get(),nullptr,im.all.put()),"srv");
        if(!d.cube)for(UINT m=0;m<d.mips;m++){
            D3D11_SHADER_RESOURCE_VIEW_DESC s={};s.Format=d.f;s.ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D;
            s.Texture2D={m,1};im.srv.emplace_back();
            Check(g.dev->CreateShaderResourceView(im.t.get(),&s,im.srv.back().put()),"mip srv");
            if(!d.chain)continue;
            D3D11_RENDER_TARGET_VIEW_DESC r={};r.Format=d.f;r.ViewDimension=D3D11_RTV_DIMENSION_TEXTURE2D;r.Texture2D.MipSlice=m;
            im.rtv.emplace_back();Check(g.dev->CreateRenderTargetView(im.t.get(),&r,im.rtv.back().put()),"rtv");
            if(!uav)continue;
            D3D11_UNORDERED_ACCESS_VIEW_DESC u={};u.Format=d.f;u.ViewDimension=D3D11_UAV_DIMENSION_TEXTURE2D;u.Texture2D.MipSlice=m;
            im.uav.emplace_back();Check(g.dev->CreateUnorderedAccessView(im.t.get(),&u,im.uav.back().put()),"uav");
        }
        return im;
    }
    Chain(Gpu& g,const fs::path& folder):dir(folder){
        std::ifstream f(folder/"chain.txt");std::string line,word;bool ended=false;
        while(std::getline(f,line)){
            std::istringstream s(line);s>>word;
            if(word=="end"){ended=true;break;}
            if(word=="tex"){
                std::string key;ImageDesc d;int fmt,n;s>>key>>d.chain>>d.w>>d.h>>d.mips>>d.slices>>fmt>>d.cube>>n;d.f=DXGI_FORMAT(fmt);
                while(n--){UINT m,sl;std::string file;s>>m>>sl>>file;d.files.emplace_back(m,sl,file);}
                if(!d.chain)external[key]=image(g,d,dir,false);
                desc[key]=d;continue;
            }
            if(word=="role"){std::string k,v;s>>k>>v;roles[k]=v;continue;}
            auto p=std::make_unique<Step>();auto& x=*p;x.op=word;s>>x.event>>x.key;
            if(word=="clear"){s>>x.dest;for(float& v:x.color)s>>v;}
            else if(word=="copy")s>>x.source>>x.dest;
            else draw(g,s,x);
            if(!s){fprintf(stderr,"parse %d\n",x.event);exit(5);}
            steps.push_back(std::move(p));
        }
        if(!ended)exit(6);
        if(fs::exists(dir/"cam.bin"))camera=buffer(g,dir/"cam.bin",D3D11_BIND_CONSTANT_BUFFER);
    }
    void draw(Gpu& g,std::istringstream& s,Step& x){
        int fmt,topo;s>>x.dest>>x.mip>>fmt>>x.output;
        auto& v=x.vp;s>>v.TopLeftX>>v.TopLeftY>>v.Width>>v.Height>>v.MinDepth>>v.MaxDepth>>topo;x.topo=D3D11_PRIMITIVE_TOPOLOGY(topo);
        s>>x.count>>x.instances>>x.indexOffset>>x.baseVertex>>x.vertexOffset>>x.instanceOffset;
        int b[8];for(int& k:b)s>>k;
        D3D11_BLEND_DESC bd={};auto& r=bd.RenderTarget[0];
        r={b[0],D3D11_BLEND(b[1]),D3D11_BLEND(b[2]),D3D11_BLEND_OP(b[3]),D3D11_BLEND(b[4]),D3D11_BLEND(b[5]),D3D11_BLEND_OP(b[6]),UINT8(b[7])};
        Check(g.dev->CreateBlendState(&bd,x.blend.put()),"blend");
        int cull,ccw,clip;s>>cull>>ccw>>clip;
        D3D11_RASTERIZER_DESC rd={D3D11_FILL_SOLID,D3D11_CULL_MODE(cull),ccw,0,0,0,clip,0,0,0};
        Check(g.dev->CreateRasterizerState(&rd,x.raster.put()),"raster");
        int ze,zf,zw,se;s>>ze>>zf>>zw>>se;
        D3D11_DEPTH_STENCIL_DESC dd={};dd.DepthEnable=ze;dd.DepthFunc=D3D11_COMPARISON_FUNC(zf);dd.DepthWriteMask=D3D11_DEPTH_WRITE_MASK(zw);dd.StencilEnable=se;
        for(auto* face:{&dd.FrontFace,&dd.BackFace}){
            int o[7];for(int& k:o)s>>k;
            face->StencilFailOp=D3D11_STENCIL_OP(o[0]);face->StencilDepthFailOp=D3D11_STENCIL_OP(o[1]);face->StencilPassOp=D3D11_STENCIL_OP(o[2]);face->StencilFunc=D3D11_COMPARISON_FUNC(o[3]);
            x.ref=o[4];dd.StencilReadMask=UINT8(o[5]);dd.StencilWriteMask=UINT8(o[6]);
        }
        Check(g.dev->CreateDepthStencilState(&dd,x.ds.put()),"depth state");
        std::string df;UINT dw,dh;s>>df>>dw>>dh;
        if(df!="-"){
            auto bytes=ReadAll(dir/df);if(bytes.size()!=size_t(dw)*dh*4)exit(7);
            D3D11_TEXTURE2D_DESC t={dw,dh,1,1,DXGI_FORMAT_R24G8_TYPELESS,{1,0},D3D11_USAGE_DEFAULT,D3D11_BIND_DEPTH_STENCIL};
            Check(g.dev->CreateTexture2D(&t,nullptr,x.dsTex.put()),"depth");
            auto st=t;st.BindFlags=0;st.Usage=D3D11_USAGE_STAGING;st.CPUAccessFlags=D3D11_CPU_ACCESS_WRITE;
            Ptr<ID3D11Texture2D> staging;Check(g.dev->CreateTexture2D(&st,nullptr,staging.put()),"depth staging");
            D3D11_MAPPED_SUBRESOURCE m;Check(g.ctx->Map(staging.get(),0,D3D11_MAP_WRITE,0,&m),"map");
            for(UINT y=0;y<dh;y++)memcpy((char*)m.pData+y*m.RowPitch,&bytes[y*dw*4],dw*4);
            g.ctx->Unmap(staging.get(),0);g.ctx->CopyResource(x.dsTex.get(),staging.get());
            if(zw){Check(g.dev->CreateTexture2D(&t,nullptr,x.dsStart.put()),"depth start");g.ctx->CopyResource(x.dsStart.get(),staging.get());}
            D3D11_DEPTH_STENCIL_VIEW_DESC vd={DXGI_FORMAT_D24_UNORM_S8_UINT,D3D11_DSV_DIMENSION_TEXTURE2D};
            Check(g.dev->CreateDepthStencilView(x.dsTex.get(),&vd,x.dsv.put()),"dsv");
        }
        int n;s>>n;std::vector<std::string> names(n);std::vector<D3D11_INPUT_ELEMENT_DESC> el(n);
        for(int i=0;i<n;i++){int f,inst;auto& e=el[i];s>>names[i]>>e.SemanticIndex>>f>>e.InputSlot>>e.AlignedByteOffset>>inst>>e.InstanceDataStepRate;
            e.SemanticName=names[i].c_str();e.Format=DXGI_FORMAT(f);e.InputSlotClass=inst?D3D11_INPUT_PER_INSTANCE_DATA:D3D11_INPUT_PER_VERTEX_DATA;}
        s>>n;while(n--){UINT slot,stride,off;std::string file;s>>slot>>stride>>off>>file;x.vbs.emplace_back(slot,buffer(g,dir/file,D3D11_BIND_VERTEX_BUFFER),stride,off);}
        s>>n;if(n){UINT stride;std::string file;s>>stride>>x.indexByte>>file;x.indexFormat=stride==2?DXGI_FORMAT_R16_UINT:DXGI_FORMAT_R32_UINT;x.index=buffer(g,dir/file,D3D11_BIND_INDEX_BUFFER);}
        for(int st=0;st<(topo>=33?4:2);st++){
            std::string file;s>>file;auto code=ReadAll(dir/file);auto& bind=x.bind[st];
            if(st==1)x.pixel=file;
            if(st==1)Check(g.dev->CreatePixelShader(code.data(),code.size(),nullptr,x.ps.put()),"ps");
            else if(st==2)Check(g.dev->CreateHullShader(code.data(),code.size(),nullptr,x.hs.put()),"hs");
            else if(st==3)Check(g.dev->CreateDomainShader(code.data(),code.size(),nullptr,x.ds5.put()),"ds");
            else{Check(g.dev->CreateVertexShader(code.data(),code.size(),nullptr,x.vs.put()),"vs");
                Check(g.dev->CreateInputLayout(el.data(),UINT(el.size()),code.data(),code.size(),x.layout.put()),"layout");}
            s>>n;while(n--){UINT slot;std::string f;s>>slot>>f;bind.cbs.emplace_back(slot,buffer(g,dir/f,D3D11_BIND_CONSTANT_BUFFER));}
            s>>n;while(n--){UINT slot;std::string k;s>>slot>>k;bind.srvs.emplace_back(slot,k);}
            s>>n;while(n--){UINT slot,filter,u,w;s>>slot>>filter>>u>>w;D3D11_SAMPLER_DESC d={};d.Filter=D3D11_FILTER(filter&0xffff);d.MaxAnisotropy=filter>>16;
                d.AddressU=D3D11_TEXTURE_ADDRESS_MODE(u);d.AddressV=d.AddressW=D3D11_TEXTURE_ADDRESS_MODE(w);d.MaxLOD=D3D11_FLOAT32_MAX;
                bind.samplers.emplace_back(slot,Ptr<ID3D11SamplerState>());Check(g.dev->CreateSamplerState(&d,bind.samplers.back().second.put()),"sampler");}
        }
    }
};

struct Shaders {
    Gpu& g;fs::path dir;std::map<std::string,Ptr<ID3D11ComputeShader>> cache;std::map<std::string,Ptr<ID3D11PixelShader>> pixel;
    Shaders(Gpu& gpu,fs::path d):g(gpu),dir(d){}
    std::vector<char> code(const std::string& file,const std::string& defines,const char* entry,const char* target){
        std::stringstream d(defines);std::string src,w;while(d>>w){auto e=w.find('=');src+="#define "+w.substr(0,e)+" "+(e==std::string::npos?"1":w.substr(e+1))+"\n";}
        src+="#include \""+file+"\"\n";
        return g.Compile(src.data(),src.size(),entry,target,(dir/"wrap.hlsl").string().c_str());
    }
    ID3D11ComputeShader* cs(const std::string& file,const std::string& defines,const char* entry="main"){
        auto& s=cache[file+defines+entry];
        if(!s.get()){auto b=code(file,defines,entry,"cs_5_0");Check(g.dev->CreateComputeShader(b.data(),b.size(),nullptr,s.put()),file.c_str());}
        return s.get();
    }
    ID3D11PixelShader* ps(const std::string& file,const std::string& defines){
        auto& s=pixel[file+defines];
        if(!s.get()){auto b=code(file,defines,"main","ps_5_0");Check(g.dev->CreatePixelShader(b.data(),b.size(),nullptr,s.put()),file.c_str());}
        return s.get();
    }
};

struct Replay {
    Gpu& g;Chain& chain;Shaders& shaders;std::string mode;std::map<std::string,Image> own;
    bool fused;bool receiver=false;std::string defines;Image tiles,crossings,kept[2];UINT turn=0;
    Replay(Gpu& gpu,Chain& c,Shaders& s,const std::string& m):g(gpu),chain(c),shaders(s),mode(m){
        fused=mode!="native";
        if(auto e=mode.find(':');e!=std::string::npos){receiver=true;defines=mode.substr(e+1);std::replace(defines.begin(),defines.end(),'+',' ');}
        tiles=Chain::image(g,ImageDesc{true,false,80,48,3,1,DXGI_FORMAT_R32G32_FLOAT,{}},c.dir,true);
        crossings=Chain::image(g,ImageDesc{true,false,640,360,1,1,DXGI_FORMAT_R16G16B16A16_UNORM,{}},c.dir,true);
        // Recovered hit depth of this and the previous frame. Replays use their own last pass as the previous frame.
        const float zero[4]={};
        for(auto& k:kept){k=Chain::image(g,ImageDesc{true,false,1280,720,1,1,DXGI_FORMAT_R16G16B16A16_FLOAT,{}},c.dir,true);g.ctx->ClearRenderTargetView(k.rtv[0].get(),zero);}
        for(auto& [k,d]:c.desc)if(d.chain)own[k]=Chain::image(g,d,c.dir,fused);
    }
    Image& at(const std::string& k){auto i=own.find(k);return i==own.end()?chain.external.at(k):i->second;}
    std::vector<char> read(const std::string& k,UINT mip){
        auto& d=chain.desc.at(k);UINT w=std::max(1u,d.w>>mip),h=std::max(1u,d.h>>mip),bpp=texelBytes(d.f);
        D3D11_TEXTURE2D_DESC t={w,h,1,1,d.f,{1,0},D3D11_USAGE_STAGING,0,D3D11_CPU_ACCESS_READ};
        Ptr<ID3D11Texture2D> st;Check(g.dev->CreateTexture2D(&t,nullptr,st.put()),"staging");
        g.ctx->CopySubresourceRegion(st.get(),0,0,0,0,at(k).t.get(),mip,nullptr);
        D3D11_MAPPED_SUBRESOURCE m;Check(g.ctx->Map(st.get(),0,D3D11_MAP_READ,0,&m),"map");
        std::vector<char> out(size_t(w)*h*bpp);for(UINT y=0;y<h;y++)memcpy(&out[size_t(y)*w*bpp],(char*)m.pData+y*m.RowPitch,w*bpp);
        g.ctx->Unmap(st.get(),0);return out;
    }
    void unbind(){
        ID3D11ShaderResourceView* n[16]={};ID3D11UnorderedAccessView* u[8]={};
        g.ctx->PSSetShaderResources(0,16,n);g.ctx->CSSetShaderResources(0,16,n);g.ctx->CSSetUnorderedAccessViews(0,8,u,nullptr);
        g.ctx->OMSetRenderTargets(0,nullptr,nullptr);
    }
    // Undoes the depth writes of the last pass. Not part of the timed work.
    void restore(){for(auto& s:chain.steps)if(s->dsStart.get())g.ctx->CopyResource(s->dsTex.get(),s->dsStart.get());}
    // The rewritten water surface stands in for the bytecode it was written from.
    ID3D11PixelShader* replaced(Step& s){
        return receiver&&s.pixel=="ps_051129e047d46922.dxbc"?shaders.ps("water.hlsl",defines):s.ps.get();
    }
    void draw(Step& s){
        auto c=g.ctx.get();unbind();
        c->IASetInputLayout(s.layout.get());c->IASetPrimitiveTopology(s.topo);
        for(auto& [slot,b,stride,off]:s.vbs)c->IASetVertexBuffers(slot,1,&b.p,&stride,&off);
        if(s.index.get())c->IASetIndexBuffer(s.index.get(),s.indexFormat,s.indexByte);
        c->VSSetShader(s.vs.get(),nullptr,0);c->PSSetShader(replaced(s),nullptr,0);c->HSSetShader(s.hs.get(),nullptr,0);c->DSSetShader(s.ds5.get(),nullptr,0);
        for(int st=0;st<4;st++){
            for(auto& [slot,b]:s.bind[st].cbs)st==0?c->VSSetConstantBuffers(slot,1,&b.p):st==1?c->PSSetConstantBuffers(slot,1,&b.p):st==2?c->HSSetConstantBuffers(slot,1,&b.p):c->DSSetConstantBuffers(slot,1,&b.p);
            for(auto& [slot,k]:s.bind[st].srvs){
                auto& im=at(k);auto* v=im.all.get();
                st==0?c->VSSetShaderResources(slot,1,&v):st==1?c->PSSetShaderResources(slot,1,&v):st==2?c->HSSetShaderResources(slot,1,&v):c->DSSetShaderResources(slot,1,&v);}
            for(auto& [slot,b]:s.bind[st].samplers)st==0?c->VSSetSamplers(slot,1,&b.p):st==1?c->PSSetSamplers(slot,1,&b.p):st==2?c->HSSetSamplers(slot,1,&b.p):c->DSSetSamplers(slot,1,&b.p);
        }
        c->RSSetState(s.raster.get());c->RSSetViewports(1,&s.vp);
        const float one[4]={1,1,1,1};c->OMSetBlendState(s.blend.get(),one,~0u);c->OMSetDepthStencilState(s.ds.get(),s.ref);
        auto* rt=at(s.dest).rtv[s.mip].get();c->OMSetRenderTargets(1,&rt,s.dsv.get());
        if(s.index.get()){if(s.instances>1)c->DrawIndexedInstanced(s.count,s.instances,s.indexOffset,s.baseVertex,s.instanceOffset);else c->DrawIndexed(s.count,s.indexOffset,s.baseVertex);}
        else{if(s.instances>1)c->DrawInstanced(s.count,s.instances,s.vertexOffset,s.instanceOffset);else c->Draw(s.count,s.vertexOffset);}
    }
    void filter(Image& im,const ImageDesc& d,bool ssr){
        auto c=g.ctx.get();unbind();
        const UINT tile=ssr?24:16;
        c->CSSetSamplers(0,1,&g.linear.p);
        for(UINT m=1;m<4;m++){
            c->CSSetShader(shaders.cs("filters.hlsl",(ssr?"SSR=1 TILE=":"WATER=1 TILE=")+std::to_string(tile)),nullptr,0);
            ID3D11UnorderedAccessView* u=nullptr;c->CSSetUnorderedAccessViews(0,1,&u,nullptr);
            auto* s=im.srv[m-1].get();c->CSSetShaderResources(0,1,&s);
            u=im.uav[m].get();c->CSSetUnorderedAccessViews(0,1,&u,nullptr);
            c->Dispatch(((d.w>>m)+tile-1)/tile,((d.h>>m)+tile-1)/tile,1);
            if(ssr&&receiver&&m<3)prepare(m+1);          // shares the waits of the filter passes
        }
        unbind();
    }
    // Tile bounds, coarse bounds, the shared march and the receivers.
    void prepare(UINT stage){
        auto c=g.ctx.get();
        auto role=[&](const char* k)->Image&{return at(chain.roles.at(k));};
        ID3D11UnorderedAccessView* none=nullptr;ID3D11ShaderResourceView* empty=nullptr;
        ID3D11ShaderResourceView* v[]={role("ssr").srv[0].get(),role("depth").srv[0].get(),role("fulldepth").srv[0].get(),role("gb1").srv[0].get(),nullptr,stage==1?nullptr:stage==2?tiles.srv[0].get():tiles.all.get()};
        c->CSSetUnorderedAccessViews(0,1,&none,nullptr);c->CSSetShaderResources(5,1,&empty);
        if(stage==4){
            ID3D11ShaderResourceView* more[]={role("previous").srv[0].get(),nullptr,crossings.all.get(),role("lit").srv[0].get(),kept[turn^1].all.get(),role("hits").srv[0].get()};
            auto* out=kept[turn].uav[0].get();
            c->CSSetShaderResources(0,4,v);c->CSSetShaderResources(4,6,more);c->CSSetUnorderedAccessViews(0,1,&out,nullptr);
            c->CSSetShader(shaders.cs("merge.hlsl",defines,"receivers"),nullptr,0);c->Dispatch(160,90,1);return;
        }
        c->CSSetConstantBuffers(7,1,&chain.camera.p);c->CSSetSamplers(0,1,&g.linear.p);c->CSSetShaderResources(0,6,v);
        auto* u=stage==1?tiles.uav[0].get():stage==2?tiles.uav[2].get():crossings.uav[0].get();
        c->CSSetUnorderedAccessViews(0,1,&u,nullptr);
        c->CSSetShader(shaders.cs("merge.hlsl",defines,stage==1?"tile":stage==2?"coarse":"packet"),nullptr,0);
        if(stage==2)c->Dispatch(5,3,1);else c->Dispatch(80,45,1);
        c->CSSetUnorderedAccessViews(0,1,&none,nullptr);
    }
    void merge(Step& s){
        auto c=g.ctx.get();unbind();
        auto role=[&](const char* k)->Image&{return at(chain.roles.at(k));};
        auto *s0=role("ssr").srv[0].get(),*h=kept[turn].all.get();c->PSSetShaderResources(0,1,&s0);c->PSSetShaderResources(10,1,&h);
        c->PSSetConstantBuffers(7,1,&chain.camera.p);
        c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);c->VSSetShader(g.vs.get(),nullptr,0);
        c->PSSetSamplers(0,1,&g.linear.p);c->PSSetShader(shaders.ps("merge.hlsl",defines),nullptr,0);
        c->RSSetState(s.raster.get());c->RSSetViewports(1,&s.vp);
        const float one[4]={1,1,1,1};c->OMSetBlendState(s.blend.get(),one,~0u);c->OMSetDepthStencilState(s.ds.get(),s.ref);
        auto* rt=at(s.dest).rtv[0].get();c->OMSetRenderTargets(1,&rt,nullptr);c->Draw(3,0);turn^=1;
    }
    void play(const std::function<void(const std::string&)>& mark,const std::function<void(const Step&)>& check){
        auto c=g.ctx.get();std::string last;bool done[2]={},sought=false,bounded=false;
        for(auto& p:chain.steps){
            auto& s=*p;
            if(!last.empty()&&last!=s.key)mark(last);
            last=s.key;
            if(fused){
                // The retained frame swaps with a second target, and the water map is fully overwritten after its clears.
                if(s.key=="history"||s.key=="water_clear")continue;
                if(s.key=="ssr_filter"||s.key=="water_filter"){
                    bool ssr=s.key=="ssr_filter";
                    if(!done[ssr]){done[ssr]=true;auto& k=chain.roles.at(ssr?"ssr":"water");filter(at(k),chain.desc.at(k),ssr);}
                    if(check&&s.dest==chain.roles.at(ssr?"ssr":"water")&&s.key!=""){
                        // Report only the last native write of each mip.
                        bool later=false;for(auto& q:chain.steps)later|=q->key==s.key&&q->event>s.event&&q->dest==s.dest&&q->mip==s.mip;
                        if(!later)check(s);
                    }
                    continue;
                }
            }
            // The tile bounds need only the half-resolution depth, so they run beside the native trace.
            if(receiver&&s.key=="trace"&&!bounded){bounded=true;unbind();prepare(1);unbind();}
            // The receivers need nothing from the water map, so they overlap the draws that fill it.
            if(receiver&&s.key=="water_base"&&!sought){sought=true;unbind();prepare(4);unbind();}
            if(s.op=="clear"){unbind();c->ClearRenderTargetView(at(s.dest).rtv[0].get(),s.color);}
            else if(s.op=="copy"){
                unbind();auto& d=chain.desc.at(s.source);
                if(d.mips==1)c->CopyResource(at(s.dest).t.get(),at(s.source).t.get());
                else c->CopySubresourceRegion(at(s.dest).t.get(),0,0,0,0,at(s.source).t.get(),0,nullptr);
            }else{if(receiver&&s.key=="merge")merge(s);else draw(s);if(check)check(s);}
        }
        unbind();mark(last);
    }
};
