"""Windows/Linux 本地流水互斥锁；关闭文件即释放，不依赖图形或外部包。"""
import os


# 取得持久文件句柄上的非阻塞排他锁；持有句柄期间保护同一路径的 SDK 流水。
def lock_flow_file(path):
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        handle.close()
        raise
    return handle
