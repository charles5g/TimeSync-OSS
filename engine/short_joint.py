"""Short-in-long multi-band joint correlation; strictly advisory."""
import numpy as np
from scipy import signal
RATE=3000

def search(reference,query,*,rate=RATE,max_seconds=2400,max_query_seconds=120,step=.02,chunk_seconds=30):
 reference=np.asarray(reference,dtype='float32');query=np.asarray(query,dtype='float32');nq=len(query);sr=int(rate)
 if len(reference)>max_seconds*sr or nq>max_query_seconds*sr:return {'status':'budget','decision':'review_only'}
 if nq<5*sr or len(reference)<nq or not np.isfinite(query).all() or not np.isfinite(reference).all():return {'status':'insufficient','decision':'review_only'}
 width=int((nq-2*int(.2*sr))//4);starts=[int(.2*sr)+i*width for i in range(4)]
 if width<sr:return {'status':'insufficient','decision':'review_only'}
 hop=max(1,int(step*sr)); count=(len(reference)-nq)//hop+1; scores=np.zeros((2,4,count),dtype='float32')
 for band,(low,high) in enumerate(((200,500),(500,1300))):
  sos=signal.butter(4,[low,high],btype='bandpass',fs=sr,output='sos');a=signal.sosfiltfilt(sos,reference).astype('float32');b=signal.sosfiltfilt(sos,query).astype('float32')
  for win,at in enumerate(starts):
   q=b[at:at+width].astype('float64');q-=q.mean();qe=np.dot(q,q)
   if qe<1e-12:return {'status':'insufficient_audio','decision':'review_only'}
   block=max(1,int(chunk_seconds*sr)//hop)
   for first in range(0,count,block):
    last=min(count,first+block);pos=first*hop+at;end=(last-1)*hop+at+width;x=a[pos:end].astype('float64');su=np.r_[0.,np.cumsum(x)];sq=np.r_[0.,np.cumsum(x*x)];var=np.maximum(sq[width:]-sq[:-width]-(su[width:]-su[:-width])**2/width,1e-15);corr=np.abs(signal.fftconvolve(x,q[::-1],mode='valid'))/np.sqrt(var*qe);scores[band,win,first:last]=corr[::hop][:last-first]
 discovery=scores[:,[0,2],:].mean(axis=(0,1));best=int(np.argmax(discovery));guard=max(1,int(3/step));far=discovery.copy();far[max(0,best-guard):min(count,best+guard+1)]=0;remote=int(np.argmax(far));near=scores[:,:,best];neighborhood=discovery.copy();mask=np.ones(count,dtype=bool);center=max(1,int(.12/step));radius=max(center+1,int(3/step));mask[max(0,best-radius):min(count,best+radius+1)]=False;mask[max(0,best-center):min(count,best+center+1)]=True;neighborhood[mask]=0;near_competitor=int(np.argmax(neighborhood));return {'near_conflict_offset':near_competitor*hop/sr,'near_conflict_score':float(neighborhood[near_competitor]),'remote_holdout_scores':scores[:,[1,3],remote].tolist(),'status':'complete','decision':'review_only','offset':best*hop/sr,'joint_score':float(discovery[best]),'remote_offset':remote*hop/sr,'remote_joint_score':float(far[remote]),'joint_ratio':float(discovery[best]/max(far[remote],1e-12)),'window_scores':near.tolist(),'window_seconds':[v/sr for v in starts],'width_seconds':width/sr,'searched_all':True}

def review_candidate(reference,item,output,*,timeout=120):
 """Search local media and optionally write a separate stereo listening sample.
 Left channel is reference, right channel is query. Never changes placement.
 """
 import os,subprocess,wave
 from pathlib import Path
 from .manual_sync import ffmpeg_executable
 def identity(p):
  s=p.stat();return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns
 def decode(row):
  path=Path(row['path']);duration=float(row['duration']);trim=float(row['trim']);stamp=identity(path)
  if duration>2400 or duration<=0:return None,None
  p=subprocess.run([ffmpeg_executable(),'-nostdin','-loglevel','error','-protocol_whitelist','file,pipe','-ss',str(trim),'-i',str(path),'-map','0:a:0','-vn','-sn','-dn','-t',str(duration),'-ac','1','-ar',str(RATE),'-f','f32le','pipe:1'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,check=False)
  if p.returncode or len(p.stdout)%4:return None,None
  return np.frombuffer(p.stdout,dtype='<f4'),stamp
 try:
  if float(item['duration'])>120:return {'status':'budget','decision':'review_only'}
  a,sa=decode(reference);b,sb=decode(item)
  if a is None or b is None:return {'status':'unavailable','decision':'review_only'}
  if len(a)<(float(reference['duration'])-.1)*RATE or len(b)<(float(item['duration'])-.1)*RATE:return {'status':'decode_incomplete','decision':'review_only'}
  result=search(a,b)
  if identity(Path(reference['path']))!=sa or identity(Path(item['path']))!=sb:return {'status':'source_changed','decision':'review_only'}
  if result['status']=='complete':
   preview_rate=16000;length=min(5.,float(item['duration']),float(reference['duration'])-result['offset'])
   def snippet(row,at):
    p=subprocess.run([ffmpeg_executable(),'-nostdin','-loglevel','error','-protocol_whitelist','file,pipe','-ss',format(float(row['trim'])+at,'.6f'),'-i',str(row['path']),'-map','0:a:0','-vn','-sn','-dn','-t',format(length,'.6f'),'-ac','1','-ar',str(preview_rate),'-f','f32le','pipe:1'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    if p.returncode or len(p.stdout)%4:return None
    return np.frombuffer(p.stdout,dtype='<f4')
   left=snippet(reference,result['offset']);right=snippet(item,0)
   if left is None or right is None:return {**result,'preview_status':'decode_error'}
   if identity(Path(reference['path']))!=sa or identity(Path(item['path']))!=sb:return {'status':'source_changed','decision':'review_only'}
   n=min(len(left),len(right),round(length*preview_rate))
   if n>=preview_rate:
    channels=[left[:n].astype('float64'),right[:n].astype('float64')]
    rms=[float(np.sqrt(np.mean(v*v))) for v in channels];active=[v for v in rms if v>=.001];target=min(max(active,default=0.),.15)
    gains=[min(8.,target/v) if v>=.001 else 1. for v in rms]
    pcm=np.stack([x*g for x,g in zip(channels,gains)],axis=1);peak=float(np.max(np.abs(pcm)));limiter=min(1.,.9/peak) if peak else 1.;pcm*=limiter
    fd=os.open(str(output),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
     with wave.open(f,'wb') as w:
      w.setnchannels(2);w.setsampwidth(2);w.setframerate(preview_rate)
      w.writeframes((np.clip(pcm,-1,1)*32767).astype('<i2').tobytes())
    result.update(audio_preview=str(output),preview_seconds=n/preview_rate,preview_rate=preview_rate,preview_gain_adjusted=True,preview_gains=[round(x*limiter,4) for x in gains],channel_order='reference_left_item_right')
  return result
 except (OSError,ValueError,subprocess.SubprocessError):return {'status':'unavailable','decision':'review_only'}
