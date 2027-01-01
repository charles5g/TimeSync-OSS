(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.TimeSyncDiagnostic=api;})(typeof window==='undefined'?globalThis:window,function(){
'use strict';
const reasons=new Set('offline unsupported decoder_timeout insufficient_audio silence_or_very_quiet insufficient_common_audio ambiguous_or_weak_match conflicting_match_or_clock_drift decoder_or_media_unavailable decode_or_audio_unavailable outside_batch_limit not_selected insufficient_unique_waveform_agreement verified_windows_too_close insufficient_overlap batch_decode_limit explicit_reference_unavailable unsupported_speed invalid_source_range source_changed_during_decode'.split(' '));
const codes=new Set('PANEL_ERROR HOST_ERROR HOST_TIMEOUT HOST_RESPONSE READ_ERROR IMPORT_ERROR MEDIA_ERROR ENGINE_NOT_FOUND ENGINE_NOT_EXECUTABLE ENGINE_START ENGINE_STATUS ENGINE_TIMEOUT ENGINE_CANCELLED'.split(' '));
const graphReasons=new Set('insufficient_independent_evidence conflicting_match_or_clock_drift insufficient_unique_waveform_agreement insufficient_overlap camera_overlap camera_source_order component_source_order_cycle'.split(' '));
function graphCounts(summary){
  const counts=Object.create(null),seen=new Set();
  for(const section of (Array.isArray(summary?.candidate_diagnostics?.graphSections)?summary.candidate_diagnostics.graphSections.slice(0,1000):[])){
    for(const row of (Array.isArray(section?.dropped)?section.dropped.slice(0,10000):[])){
      const reason=graphReasons.has(row?.reason)?row.reason:'other';
      if(typeof row?.referenceId!=='string'||typeof row?.itemId!=='string'||row.referenceId.length>256||row.itemId.length>256) continue;
      const pair=[row.referenceId,row.itemId].sort();
      const key=JSON.stringify([pair,reason]);
      if(seen.has(key))continue;seen.add(key);counts[reason]=(counts[reason]||0)+1;
    }
  }
  return counts;
}
const ver=v=>typeof v==='string'&&/^\d{1,3}(\.\d{1,6}){0,3}$/.test(v)?v:'unknown';
function build(input){input=input||{};let counts={};for(const x of (Array.isArray(input.reasons)?input.reasons.slice(0,10000):[])){let k=reasons.has(x)?x:'other';counts[k]=(counts[k]||0)+1;}let graph_rejections={};for(const k of [...graphReasons,'other']){const n=input.graph_rejections?.[k];if(Number.isSafeInteger(n)&&n>0&&n<=1000000)graph_rejections[k]=n;}let errors=[];for(const x of (Array.isArray(input.errors)?input.errors.slice(-32):[]))if(codes.has(x))errors.push(x);let summary={};for(const k of ['ranked','overlaps','unique_verified_pairs','review','alone','different_sound']){let n=input.summary?.[k];if(Number.isSafeInteger(n)&&n>=0&&n<=1000000)summary[k]=n;}return {schema:1,version:ver(input.version),host:ver(input.host),macos:ver(input.macos),engine:input.engine===true?'available':'unavailable_or_unknown',summary,counts,graph_rejections,errors};}
function zip(input){let data=unescape(encodeURIComponent(JSON.stringify(build(input),null,2)+'\n')),name='diagnostic.json',crc=0xffffffff;for(let i=0;i<data.length;i++){crc^=data.charCodeAt(i);for(let j=0;j<8;j++)crc=(crc>>>1)^(-(crc&1)&0xedb88320);}crc=(crc^0xffffffff)>>>0;const u16=n=>String.fromCharCode(n&255,(n>>>8)&255),u32=n=>u16(n&65535)+u16(n>>>16),size=data.length;let local='PK\x03\x04'+u16(20)+u16(0)+u16(0)+u16(0)+u16(0)+u32(crc)+u32(size)+u32(size)+u16(name.length)+u16(0)+name+data;let cd='PK\x01\x02'+u16(20)+u16(20)+u16(0)+u16(0)+u16(0)+u16(0)+u32(crc)+u32(size)+u32(size)+u16(name.length)+u16(0)+u16(0)+u16(0)+u16(0)+u32(0)+u32(0)+name;return btoa(local+cd+'PK\x05\x06'+u16(0)+u16(0)+u16(1)+u16(1)+u32(cd.length)+u32(local.length)+u16(0));}
return {build,zip,graphCounts};});
