import{sourceOf as base}from'../default-all/source.mjs';import{patch,sha}from'../default-all/source.mjs';
export function sourceOf({dynamic=false,profile=false,serial=false}={}){
 let s=base();if(sha(s)!=='a6d1a5da2624202769b583d9631576c4d95a3af206567f96b0dd4fe8c87d0104')throw Error('Default baseline changed');if(serial){if(dynamic||profile)throw Error('Serial reference must stand alone');return patch(s,'parallel(p.nodeLimit==0&&p.worlds.size()>1)','parallel(false)');}if(!dynamic&&!profile)return s;
 const start=s.indexOf('        if(parallel){std::vector<std::future<void>> tasks;'),end=s.indexOf('\n        Row r=summarize(m,scores,uncertain);',start);if(start<0||end<0)throw Error('Unique world batch anchor missing');
 s=s.slice(0,start)+`        if(parallel){std::vector<std::future<void>> tasks;std::exception_ptr error;jobsActive=true;std::atomic<size_t> nextWorld{0};
            ${profile?'const auto batchStart=std::chrono::steady_clock::now();std::array<double,4> busy{},finish{};std::array<uint64_t,4> counts{};':''}
            auto work=[&](size_t i,size_t lane){${profile?'const auto begin=std::chrono::steady_clock::now();auto record=[&](){busy[lane]+=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-begin).count();counts[lane]++;};try{':''}
                scores[i]=sample(workers[i],s.worlds[i],i,m,depth-1);
                ${profile?'record();}catch(...){record();throw;}':''}
            };
            try{for(size_t lane=0;lane<lanes;lane++){poolTasks++;tasks.push_back(pool->submit([&,lane]{
                ${dynamic?'for(;;){const size_t i=nextWorld.fetch_add(1,std::memory_order_relaxed);if(i>=s.worlds.size())break;work(i,lane);}':'for(size_t i=lane;i<s.worlds.size();i+=lanes)work(i,lane);'}
                ${profile?'finish[lane]=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-batchStart).count();':''}
            }));}}catch(...){error=std::current_exception();}
            for(auto& task:tasks)try{while(task.wait_for(std::chrono::milliseconds(5))!=std::future_status::ready)if(poll)poll();task.get();}catch(...){if(!error)error=std::current_exception();}
            ${profile?'const double wall=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-batchStart).count();queueWallMs+=wall;double workMs=0,lo=inf,hi=0;for(size_t lane=0;lane<lanes;lane++){workMs+=busy[lane];lo=std::min(lo,finish[lane]);hi=std::max(hi,finish[lane]);queueLaneMs[lane]+=busy[lane];queueLaneTasks[lane]+=counts[lane];}queueWorkMs+=workMs;queueIdleMs+=std::max(0.0,wall*lanes-workMs);queueTailMs+=std::max(0.0,hi-lo);queueBatches++;if(error)queueInterrupted++;':''}
            jobsActive=false;update();if(error)std::rethrow_exception(error);
        }else for(size_t i=0;i<s.worlds.size();i++)scores[i]=sample(s,s.worlds[i],i,m,depth-1);`+s.slice(end);
 if(profile){s=patch(s,'uint64_t poolTasks=0;','uint64_t poolTasks=0,queueBatches=0,queueInterrupted=0;double queueWallMs=0,queueWorkMs=0,queueIdleMs=0,queueTailMs=0;std::array<double,4> queueLaneMs{};std::array<uint64_t,4> queueLaneTasks{};');s=patch(s,'    void writeFeatures()const{',`    void writeQueueProfile()const{std::cout<<",\\\"worldQueueProfile\\\":{\\\"batches\\\":"<<queueBatches<<",\\\"interrupted\\\":"<<queueInterrupted<<",\\\"batchWallMs\\\":"<<queueWallMs<<",\\\"workerBusyWallMs\\\":"<<queueWorkMs<<",\\\"slotIdleWallMs\\\":"<<queueIdleMs<<",\\\"finishSpreadMs\\\":"<<queueTailMs<<",\\\"laneTasks\\\":[";for(size_t i=0;i<lanes;i++){if(i)std::cout<<',';std::cout<<queueLaneTasks[i];}std::cout<<"],\\\"laneBusyWallMs\\\":[";for(size_t i=0;i<lanes;i++){if(i)std::cout<<',';std::cout<<queueLaneMs[i];}std::cout<<"]}";}
    void writeFeatures()const{`);s=patch(s,'session.writeFeatures();','session.writeFeatures();session.writeQueueProfile();');}
 return s;
}
