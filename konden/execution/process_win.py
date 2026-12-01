"""Managed raw Windows task process lifetime."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
from pathlib import Path
import subprocess
import time

k = c.WinDLL('kernel32', use_last_error=True)
INVALID = c.c_void_p(-1).value

def api(name, args, result):
    fn = getattr(k, name)
    fn.argtypes, fn.restype = args, result
    return fn

def checked(ok):
    if not ok:
        raise c.WinError(c.get_last_error())
    return ok

close_handle = api('CloseHandle', [w.HANDLE], w.BOOL)

class Startup(c.Structure):
    _fields_ = [('cb',w.DWORD),('reserved',w.LPWSTR),('desktop',w.LPWSTR),('title',w.LPWSTR),
        ('x',w.DWORD),('y',w.DWORD),('xsize',w.DWORD),('ysize',w.DWORD),('xchars',w.DWORD),('ychars',w.DWORD),
        ('fill',w.DWORD),('flags',w.DWORD),('show',w.WORD),('reserved2len',w.WORD),('reserved2',c.c_void_p),
        ('stdin',w.HANDLE),('stdout',w.HANDLE),('stderr',w.HANDLE)]
class ProcessInfo(c.Structure):
    _fields_ = [('process',w.HANDLE),('thread',w.HANDLE),('pid',w.DWORD),('tid',w.DWORD)]
class StartupEx(c.Structure):
    _fields_ = [('base',Startup),('attributes',c.c_void_p)]
class BasicLimits(c.Structure):
    _fields_ = [('time1',c.c_longlong),('time2',c.c_longlong),('flags',w.DWORD),('minws',c.c_size_t),('maxws',c.c_size_t),('active',w.DWORD),('affinity',c.c_size_t),('priority',w.DWORD),('scheduling',w.DWORD)]
class Limits(c.Structure):
    _fields_ = [('basic',BasicLimits),('io',c.c_ulonglong*6),('process_memory',c.c_size_t),('job_memory',c.c_size_t),('peak_process',c.c_size_t),('peak_job',c.c_size_t)]
class Accounting(c.Structure):
    _fields_ = [('times',c.c_longlong*4),('faults',w.DWORD),('total',w.DWORD),('active',w.DWORD),('terminated',w.DWORD)]
create_job = api('CreateJobObjectW',[c.c_void_p,w.LPCWSTR],w.HANDLE)
set_job = api('SetInformationJobObject',[w.HANDLE,c.c_int,c.c_void_p,w.DWORD],w.BOOL)
query_job = api('QueryInformationJobObject',[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.c_void_p],w.BOOL)
assign_job = api('AssignProcessToJobObject',[w.HANDLE,w.HANDLE],w.BOOL)
terminate_job = api('TerminateJobObject',[w.HANDLE,w.UINT],w.BOOL)
create_process = api('CreateProcessW',[w.LPCWSTR,w.LPWSTR,c.c_void_p,c.c_void_p,w.BOOL,w.DWORD,c.c_void_p,w.LPCWSTR,c.POINTER(Startup),c.POINTER(ProcessInfo)],w.BOOL)
resume_thread = api('ResumeThread',[w.HANDLE],w.DWORD)
wait_object = api('WaitForSingleObject',[w.HANDLE,w.DWORD],w.DWORD)
exit_code = api('GetExitCodeProcess',[w.HANDLE,c.POINTER(w.DWORD)],w.BOOL)
terminate_process = api('TerminateProcess',[w.HANDLE,w.UINT],w.BOOL)
initialize_attributes = api('InitializeProcThreadAttributeList',[c.c_void_p,w.DWORD,w.DWORD,c.POINTER(c.c_size_t)],w.BOOL)
update_attribute = api('UpdateProcThreadAttribute',[c.c_void_p,w.DWORD,c.c_size_t,c.c_void_p,c.c_size_t,c.c_void_p,c.c_void_p],w.BOOL)
delete_attributes = api('DeleteProcThreadAttributeList',[c.c_void_p],None)


@contextmanager
def _stdio_startup(streams):
    size = c.c_size_t()
    initialize_attributes(None,1,0,c.byref(size))
    if not size.value:
        raise c.WinError(c.get_last_error())
    attributes = c.create_string_buffer(size.value)
    checked(initialize_attributes(attributes,1,0,c.byref(size)))
    try:
        startup = StartupEx()
        startup.base.cb,startup.base.flags = c.sizeof(startup),0x100
        handles = (w.HANDLE*3)(*(msvcrt.get_osfhandle(stream.fileno()) for stream in streams))
        startup.base.stdin,startup.base.stdout,startup.base.stderr = handles
        startup.attributes = c.cast(attributes,c.c_void_p)
        checked(update_attribute(attributes,0,0x20002,handles,c.sizeof(handles),None,None))
        yield c.cast(c.byref(startup),c.POINTER(Startup))
    finally:
        delete_attributes(attributes)

class Running:
    def __init__(self,argv, cwd, environment, log_dir, *, stdio=None):
        self.job = checked(create_job(None,None))
        self.info = ProcessInfo()
        self.logs = []
        limits = Limits()
        limits.basic.flags = 0x2000  # KILL_ON_JOB_CLOSE
        try:
            checked(set_job(self.job,9,c.byref(limits),c.sizeof(limits)))
            if stdio is None:
                for name, mode in [('stdin.bin','rb'),('stdout.bin','wb'),('stderr.bin','wb')]:
                    path = Path(log_dir)/name
                    if mode == 'rb':
                        path.write_bytes(b'')
                    self.logs.append(path.open(mode))
            streams = self.logs if stdio is None else stdio
            for stream in streams:
                os.set_inheritable(stream.fileno(),True)
            env = c.create_unicode_buffer('\0'.join(f'{key}={value}' for key,value in sorted(environment.items(),key=lambda p:p[0].upper()))+'\0\0')
            command = c.create_unicode_buffer(subprocess.list2cmdline([str(a) for a in argv]))
            # No user instruction runs before the process belongs to the Job.
            with _stdio_startup(streams) as startup:
                checked(create_process(str(argv[0]),command,None,None,True,4|0x400|0x08000000|0x80000,env,str(cwd),startup,c.byref(self.info)))
            checked(assign_job(self.job,self.info.process))
            if resume_thread(self.info.thread) == 0xffffffff:
                raise c.WinError(c.get_last_error())
        except BaseException:
            self.close()
            raise
        finally:
            for stream in self.logs if stdio is None else stdio:
                if not stream.closed:
                    os.set_inheritable(stream.fileno(),False)

    def wait(self, timeout=60, cancel_event=None):
        start = time.monotonic()
        timed_out = False
        interrupted = False
        while wait_object(self.info.process,20) == 0x102:
            if cancel_event is not None and cancel_event.is_set():
                interrupted=True
                checked(terminate_job(self.job,130))
                break
            if time.monotonic()-start >= timeout:
                timed_out = True
                checked(terminate_job(self.job,124))
                break
        checked(wait_object(self.info.process,10000) == 0)
        code = w.DWORD()
        checked(exit_code(self.info.process,c.byref(code)))
        # Shell exit does not make surviving descendants a completed foreground command.
        checked(terminate_job(self.job,125))
        deadline = time.monotonic()+10
        while True:
            accounting = Accounting()
            checked(query_job(self.job,1,c.byref(accounting),c.sizeof(accounting),None))
            if accounting.active == 0:
                break
            if time.monotonic() > deadline:
                raise TimeoutError('Job did not drain')
            time.sleep(.01)
        self.close()
        return {'exit_code':code.value,'timed_out':timed_out,'interrupted':interrupted,'duration_ms':(time.monotonic()-start)*1000}

    @property
    def pid(self):
        return self.info.pid

    def poll(self, *, leader_only=False):
        accounting = Accounting()
        checked(query_job(self.job,1,c.byref(accounting),c.sizeof(accounting),None))
        if accounting.active and not leader_only:
            return None
        state = wait_object(self.info.process,0)
        if state == 0x102:
            return None
        checked(state == 0)
        code = w.DWORD()
        checked(exit_code(self.info.process,c.byref(code)))
        return code.value

    def close(self):
        if self.job:
            checked(terminate_job(self.job,130))
        if self.info.process and wait_object(self.info.process,0)==0x102:
            if not terminate_process(self.info.process,130):
                error = c.get_last_error()
                if error != 5:
                    raise c.WinError(error)
            checked(wait_object(self.info.process,10000)==0)
        if self.job:
            deadline = time.monotonic()+10
            while True:
                accounting = Accounting()
                checked(query_job(self.job,1,c.byref(accounting),c.sizeof(accounting),None))
                if accounting.active == 0:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError('Job did not drain')
                time.sleep(.01)
            checked(close_handle(self.job))
            self.job = None
        for handle in [self.info.thread,self.info.process]:
            if handle:
                checked(close_handle(handle))
        self.info.thread,self.info.process = None,None
        for stream in self.logs:
            if not stream.closed:
                stream.flush()
                if stream.writable():
                    os.fsync(stream.fileno())
                stream.close()
