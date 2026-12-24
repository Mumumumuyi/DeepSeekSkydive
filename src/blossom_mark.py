# -*- coding: utf-8 -*-
"""花球的形状（归一化：原点=中心，x 向右、y 向下）。两个形状都是本项目自己画的，用公式 / 手写坐标生成。

OUTER = 五瓣花轮廓（闭合多边形）；INNER = 花心里的鼠标指针（闭合多边形）
"""
import math


def _petals(n=180, lobes=5):
    pts = []
    for i in range(n):
        a = 2 * math.pi * i / n
        r = 0.90 + 0.11 * math.cos(lobes * a) - 0.015 * math.cos(2 * lobes * a)
        th = a - math.pi / 2                    # 一瓣朝正上方
        pts.append([round(r * math.cos(th), 4), round(r * math.sin(th), 4)])
    return pts


OUTER = _petals()
INNER = [[-0.24, -0.40], [-0.24, 0.27], [-0.08, 0.13], [0.03, 0.39], [0.15, 0.34], [0.04, 0.08], [0.25, 0.07]]
