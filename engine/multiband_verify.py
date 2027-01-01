"""Experimental independent multi-band review. Never authorizes timeline placement.

The returned candidate is bounded to the supplied reference excerpt; it does
not establish uniqueness over the rest of a recording or absence of clock drift.
"""
import numpy as np
from scipy import signal

RATE=8000
BANDS=((200,700),(700,1400),(1400,3000))

def inspect(reference,item,*,echo_radius=.4):
    if len(item)<7*RATE or len(reference)<len(item)+RATE:return {'status':'insufficient_duration'}
    count=3*RATE
    positions=(int(.3*RATE),len(item)-count-int(.3*RATE))
    if positions[1]-positions[0]<count:return {'status':'insufficient_independent_windows'}
    matrix=[]
    for low,high in BANDS:
        sos=signal.butter(4,[low,high],btype='bandpass',fs=RATE,output='sos')
        ref=np.diff(signal.sosfiltfilt(sos,reference),prepend=0)
        test=np.diff(signal.sosfiltfilt(sos,item),prepend=0)
        rs=np.r_[0.,np.cumsum(ref)];sq=np.r_[0.,np.cumsum(ref*ref)]
        windows=[]
        for position in positions:
            q=test[position:position+count].copy();q-=q.mean()
            energy=np.dot(q,q)
            if energy<1e-12:return {'status':'insufficient_audio'}
            variance=np.maximum(sq[count:]-sq[:-count]-(rs[count:]-rs[:-count])**2/count,1e-20)
            corr=np.abs(signal.correlate(ref,q,mode='valid',method='fft'))/np.sqrt(variance*energy)
            best=int(np.argmax(corr));score=float(corr[best]);ex=int(echo_radius*RATE)
            other=max(np.max(corr[:max(0,best-ex)],initial=0),np.max(corr[min(len(corr),best+ex+1):],initial=0))
            windows.append(dict(offset=(best-position)/RATE,score=score,remote=float(other),ratio=score/max(float(other),1e-12)))
        matrix.append(windows)
    # Independent 3-second windows and independent bands must nominate the
    # same offset. Close reflections compete locally; distant repeats compete
    # globally over the supplied excerpt. This path remains review-only.
    good=[pair for pair in matrix if all(w['score']>=.12 and w['ratio']>=1.6 for w in pair) and abs(pair[0]['offset']-pair[1]['offset'])<=.012]
    offsets=[w['offset'] for pair in good for w in pair]
    center=float(np.median(offsets)) if offsets else None
    # Do not discard a strong contradictory observation merely because its
    # other time window is weak. A changing arrival path remains review-only.
    conflicting=bool(center is not None and any(abs(w['offset']-center)>.012
        for pair in matrix for w in pair if w['score']>=.12 and w['ratio']>=1.6))
    accepted=len(good)>=2 and max(offsets)-min(offsets)<=.012 and not conflicting
    return {'status':'review_candidate' if accepted else 'ambiguous' if conflicting else 'unverified','offset':center if accepted else None,
            'scope':'reference_excerpt_only','bands':matrix,'qualified_bands':len(good)}
