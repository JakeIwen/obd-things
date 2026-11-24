"""Kernel receive filters that pass only diagnostic-tester requests on C-CAN.

Shared by the receive-only tester watches (the hourly drive DTC read's
foreign-tester watch and the broker's scan-tool watch) so the filter set is
defined once. Requests only: a tester sends them; a module only answers.
"""
from projects.vehicle_data import pcm_electrical as pcm

FLAGS_MASK = pcm.CAN_EFF_FLAG | pcm.CAN_RTR_FLAG
# Linux routes filters whose mask includes ERR to its error-only receiver.
# Keep ERR out so ordinary frames arrive; the watches reject it in userspace.
# Standard IDs must not match the low bits of an extended tester request.
# 29-bit physical 18DAxxFx, 29-bit functional 18DBxxFx (sources F0-FF),
# 11-bit functional 7DF and 11-bit physical 7E0-7E7.
FILTERS = ((pcm.CAN_EFF_FLAG | 0x18DA00F0, FLAGS_MASK | 0x1FFF00F0),
           (pcm.CAN_EFF_FLAG | 0x18DB00F0, FLAGS_MASK | 0x1FFF00F0),
           (0x7DF, FLAGS_MASK | 0x7FF), (0x7E0, FLAGS_MASK | 0x7F8))
