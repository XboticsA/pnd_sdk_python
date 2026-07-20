"""Adam 系列上肢（手臂）控制例程。

关节顺序、PD、位姿全部配置在同目录的 arm_control_config.json 里。
本例程只控制手臂关节，其余关节（腿/腰/颈）保持启动时刻的实测角。
动作流程：双臂复位(default) -> 水平张开(spread) -> 放下(down) -> 退出控制(手臂变软)。
退出控制后持续发送指令保持，直到 Ctrl+C。

用法:
    python3 arm_control_example.py --robot adam_lite --net lo
"""

import argparse
import json
import threading
import time
from pathlib import Path

import numpy as np

from pndbotics_sdk_py.core.channel import (
    ChannelPublisher,
    ChannelSubscriber,
    ChannelFactoryInitialize,
)
from pndbotics_sdk_py.idl.default import pnd_adam_msg_dds__LowCmd_
from pndbotics_sdk_py.idl.pnd_adam.msg.dds_ import LowCmd_, LowState_

ARM_KEYWORDS = ("shoulder", "elbow", "wrist")
CONFIG_PATH = Path(__file__).with_name("arm_control_config.json")

low_state = None


def low_state_handler(msg):
    global low_state
    low_state = msg


def base_name(joint_name):
    for suffix in ("_Left", "_Right"):
        if joint_name.endswith(suffix):
            return joint_name[: -len(suffix)]
    return joint_name


def main():
    parser = argparse.ArgumentParser(description="Adam 上肢（手臂）控制例程")
    parser.add_argument("--robot", default="adam_pro", help="机器人类型")
    parser.add_argument("--net", default="lo", help="DDS 网卡名")
    args = parser.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if args.robot not in cfg["robots"]:
        raise SystemExit(f"未知机型 {args.robot}，可选: {list(cfg['robots'])}")

    joint_order = cfg["robots"][args.robot]
    n = len(joint_order)
    arm_ids = [i for i, name in enumerate(joint_order)
               if any(k in name.lower() for k in ARM_KEYWORDS)]
    kp = [cfg["pd"][base_name(name)]["kp"] for name in joint_order]
    kd = [cfg["pd"][base_name(name)]["kd"] for name in joint_order]
    poses = cfg["poses"]
    dt = cfg["control_dt"]
    max_delta = cfg["max_joint_velocity"] * dt

    print("警告：运行前请确保机器人周围没有障碍物。")
    input("按回车继续 ...")

    ChannelFactoryInitialize(1, args.net)
    pub = ChannelPublisher("rt/lowcmd", LowCmd_)
    pub.Init()
    sub = ChannelSubscriber("rt/lowstate", LowState_)
    sub.Init(low_state_handler, 1)

    print("等待 low_state 数据 ...")
    while low_state is None:
        time.sleep(0.01)

    # 非手臂关节保持启动时刻实测角。
    hold_q = [low_state.motor_state[i].q for i in range(n)]
    cmd = pnd_adam_msg_dds__LowCmd_(n)

    def arm_target(pose_name):
        return np.array([poses[pose_name][joint_order[i]] for i in arm_ids],
                        dtype=float)

    def set_cmd(arm_q, arm_kp_scale=1.0):
        """只更新指令内容；实际发送交给后台线程持续进行。"""
        for i in range(n):
            cmd.motor_cmd[i].mode = 1
            cmd.motor_cmd[i].q = float(hold_q[i])
            cmd.motor_cmd[i].dq = 0.0
            cmd.motor_cmd[i].tau = 0.0
            cmd.motor_cmd[i].kp = float(kp[i])
            cmd.motor_cmd[i].kd = float(kd[i])
        for k, j in enumerate(arm_ids):
            cmd.motor_cmd[j].q = float(arm_q[k])
            cmd.motor_cmd[j].kp = float(kp[j] * arm_kp_scale)

    def publisher_loop():
        while True:
            pub.Write(cmd)
            time.sleep(dt)

    current = np.array([low_state.motor_state[i].q for i in arm_ids],
                       dtype=float)
    # 先填好“保持当前手臂角”的指令，再开后台线程持续发送（等回车时也不停发）。
    set_cmd(current)
    threading.Thread(target=publisher_loop, daemon=True).start()

    def move_to(current, target):
        current = current.copy()
        while np.max(np.abs(target - current)) > 1e-3:
            current += np.clip(target - current, -max_delta, max_delta)
            set_cmd(current)
            time.sleep(dt)
        time.sleep(1.0)  # 到位后保持一会儿
        return target.copy()

    print(f"机型 {args.robot}: {n} 关节，手臂 {len(arm_ids)} 关节")
    print("后台已开始持续发送 lowcmd（等回车/退出后也一直发，直到 Ctrl+C）。")

    input("按回车：① 双臂复位 (default) ...")
    current = move_to(current, arm_target("default"))

    input("按回车：② 双臂水平张开 (spread) ...")
    current = move_to(current, arm_target("spread"))

    input("按回车：③ 双臂放下 (down) ...")
    current = move_to(current, arm_target("down"))

    input("按回车：④ 退出控制（手臂变软，持续发送直到 Ctrl+C）...")
    ramp = int(1.5 / dt)
    for step in range(1, ramp + 1):
        set_cmd(current, arm_kp_scale=max(0.0, 1.0 - step / ramp))
        time.sleep(dt)
    set_cmd(current, arm_kp_scale=0.0)
    print("退出控制：持续发送 damping 指令中，按 Ctrl+C 结束。")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n已退出。")


if __name__ == "__main__":
    main()
