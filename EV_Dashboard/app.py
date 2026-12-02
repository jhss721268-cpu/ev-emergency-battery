#!/usr/bin/env python3
"""EV emergency power MVP. Real mode never substitutes simulated sensor readings."""
import argparse, json, time, threading, math, signal, sys, os
from collections import deque
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / 'config.json').read_text())

class INA219:
    def __init__(self, bus=1, address=0x40, shunt=0.1):
        from smbus import SMBus
        self.bus = SMBus(bus); self.address = address; self.shunt = shunt
        try: self.bus.write_i2c_block_data(address, 0, [0x39, 0x9F])
        except Exception:
            self.bus.close(); raise
    def reg(self, reg):
        a,b=self.bus.read_i2c_block_data(self.address, reg, 2)
        return (a<<8)|b
    def read(self):
        raw=self.reg(1); raw=raw-65536 if raw&0x8000 else raw
        v=(self.reg(2)>>3)*0.004
        if abs(raw)>=31990: raise ValueError('INA219 측정 범위 초과')
        i=raw*0.00001/self.shunt
        return round(v,3),round(i,4)
    def close(self): self.bus.close()

class Monitor:
    def __init__(self, demo=False):
        self.demo=demo; self.lock=threading.RLock(); self.stop=threading.Event()
        self.ina=self.sensor=self.led=None; self.v=self.i=None
        self.ina_error='연결 확인 중'; self.gpio_error='연결 확인 중'; self.led_error=None
        self.history=deque(maxlen=300); self.events=deque(maxlen=50)
        self.alert=False; self.last_shock=0.; self.count=0; self.last_read=None; self.started=time.monotonic()
        self.log('시스템 시작','info')
        if demo: self.gpio_error=self.ina_error=None
        else: self.init_gpio()
    def log(self, message, kind='info'):
        with self.lock: self.events.appendleft(dict(time=time.time(),message=message,kind=kind))
    def init_gpio(self):
        try:
            from gpiozero import LED, DigitalInputDevice
            self.led=LED(CFG['led_gpio'],initial_value=False)
        except Exception as e: self.led_error=str(e); self.log('LED 초기화 실패','error')
        try:
            from gpiozero import DigitalInputDevice
            self.sensor=DigitalInputDevice(CFG['shock_gpio'],pull_up=None,active_state=bool(CFG['shock_active_level']))
            self.sensor.when_activated=self.shock
            self.gpio_error=None; self.log('SW-420 연결 초기화','info')
        except Exception as e: self.gpio_error=str(e); self.log('SW-420 초기화 실패','error')
    def shock(self):
        with self.lock:
            now=time.monotonic()
            if now-self.last_shock>=1 or not self.alert:
                self.count+=1; self.log('충격 신호 감지 · 수동 전원 차단 권고','shock')
            self.last_shock=now; self.alert=True
            if self.led is not None:
                try: self.led.on(); self.led_error=None
                except Exception as e: self.led_error=str(e)
    def acknowledge(self):
        with self.lock:
            if self.gpio_error and not self.demo: return False,'진동센서 상태를 먼저 확인하세요.'
            if self.sensor is not None and self.sensor.is_active: return False,'진동 신호가 아직 감지되고 있습니다.'
            if self.alert and time.monotonic()-self.last_shock<2: return False,'충격 신호가 멈춘 뒤 2초 후 확인하세요.'
            self.alert=False
            if self.led is not None:
                try: self.led.off(); self.led_error=None
                except Exception as e: self.led_error=str(e)
            self.log('경고 확인 · 사용자 초기화','info'); return True,'경고 해제'
    def read_loop(self):
        next_sample=0
        while not self.stop.is_set():
            now=time.monotonic()
            if self.sensor is not None and self.sensor.is_active and not self.alert: self.shock()
            if now>=next_sample:
                next_sample=now+1
                try:
                    if self.demo:
                        elapsed=now-self.started
                        v=5*(1-math.exp(-(elapsed+150)/100)); i=(5-v)/10
                    else:
                        if self.ina is None: self.ina=INA219(address=int(CFG['ina_address'],0),shunt=CFG['shunt_ohms'])
                        v,i=self.ina.read()
                    with self.lock:
                        if self.ina_error: self.log('INA219 측정 시작 / 복구','info')
                        self.ina_error=None; self.v=round(v,3); self.i=round(i,4); self.last_read=time.time()
                except Exception as e:
                    with self.lock:
                        if self.ina_error != str(e): self.log('INA219 측정 실패','error')
                        self.ina_error=str(e); self.v=self.i=None
                    if self.ina is not None:
                        try: self.ina.close()
                        except Exception: pass
                        self.ina=None
                with self.lock: self.history.append(dict(t=time.time(),v=self.v,i=self.i))
            self.stop.wait(0.05)
    def snapshot(self):
        with self.lock:
            v,i=self.v,self.i
            energy=0.5*CFG['capacitance_f']*v*v if v is not None else None
            pct=max(0,min(100,100*(v/CFG['target_voltage'])**2)) if v is not None else None
            return dict(demo=self.demo,voltage=v,current=i,power=round(v*i,4) if v is not None else None,
                        energy=energy,percent=pct,alert=self.alert,count=self.count,ina_error=self.ina_error,
                        gpio_error=self.gpio_error,led_error=self.led_error,
                        led_state=(self.alert if self.demo else (bool(self.led.value) if self.led is not None and not self.led_error else None)),
                        raw=(int(self.sensor.pin.state) if self.sensor is not None else None),active_level=CFG['shock_active_level'],
                        last_read=self.last_read,history=list(self.history),events=list(self.events),
                        target=CFG['target_voltage'],cap=CFG['capacitance_f'])
    def close(self):
        self.stop.set()
        if self.sensor is not None: self.sensor.close()
        if self.led is not None: self.led.off(); self.led.close()
        if self.ina is not None: self.ina.close()

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--demo',action='store_true'); parser.add_argument('--port',type=int,default=8080); parser.add_argument('--host',default='127.0.0.1'); args=parser.parse_args()
    monitor=Monitor(args.demo)
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*a,**kw): super().__init__(*a,directory=str(ROOT/'web'),**kw)
        def send_json(self,data,status=200):
            b=json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            if self.path=='/api/state': self.send_json(monitor.snapshot())
            else: super().do_GET()
        def do_POST(self):
            if self.path=='/api/ack':
                ok,msg=monitor.acknowledge(); self.send_json(dict(ok=ok,message=msg),200 if ok else 409)
            elif self.path=='/api/demo-shock' and args.demo: monitor.shock(); self.send_json({'ok':True})
            else: self.send_json({'ok':False},404)
        def log_message(self, fmt,*args): pass
    server=ThreadingHTTPServer((args.host,args.port),Handler)
    worker=threading.Thread(target=monitor.read_loop,daemon=True); worker.start()
    print(f'EV Dashboard: http://{args.host}:{args.port} | {"DEMO" if args.demo else "REAL"}',flush=True)
    def stop(*_): threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
    try: server.serve_forever()
    finally: monitor.stop.set(); worker.join(timeout=3); monitor.close(); server.server_close()
if __name__=='__main__': main()
