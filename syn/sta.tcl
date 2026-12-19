# Static timing on the mapped netlist with OpenSTA. Run by oss_synth.py.
#
# One ideal clock on clk. Reports the smallest period the netlist meets, with
# the I/O budgets below scaled to that period:
#
#   s_axis_rx_*           25% in: the MAC drives them from registers
#   everything else       40% each way, neighbour unknown
#
# Environment: STA_LIB, STA_NETLIST, STA_TOP, STA_PERIOD_NS, STA_OUT.
# Optional: STA_BB_LIB, STA_DRIVER, STA_LOAD_PF.

proc envdef {name default} {
  global env
  return [expr {[info exists env($name)] ? $env($name) : $default}]
}

set LIB     $env(STA_LIB)
set NETLIST $env(STA_NETLIST)
set TOP     $env(STA_TOP)
set PERIOD  $env(STA_PERIOD_NS)
set OUT     $env(STA_OUT)
set DRIVER  [envdef STA_DRIVER ""]
set LOAD_PF [envdef STA_LOAD_PF 0.001]

read_liberty $LIB
# Must come after read_liberty: units default to the library's (ps for ASAP7)
# and an earlier set_cmd_units is ignored.
set_cmd_units -time ns -capacitance pf -resistance kohm -voltage v
# SRAM black boxes, written by blackbox_lib.py.
if {[info exists env(STA_BB_LIB)] && [file exists $env(STA_BB_LIB)]} {
  read_liberty $env(STA_BB_LIB)
}
read_verilog $NETLIST
link_design $TOP

# Reset. Below nic_top the reset port is already synchronized, so the path
# from the port to the async pins is not timed. In nic_top the synchronizer's
# output reaches every flop: that net is a tree built in place and route, and
# it is treated as ideal here by not timing paths that start at the
# synchronizer.
foreach rp {arst_n rst_n} {
  if {[llength [get_ports -quiet $rp]] > 0} { set_false_path -from [get_ports $rp] }
}
set rs [get_cells -quiet *u_reset_sync*]
if {[llength $rs] > 0} { set_false_path -from $rs }

# The reset must only reach asynchronous pins. If it reaches a D pin, some
# register is written in a reset block without being reset there, the reset
# has become a data input to its enable, and the slew of that untimed net
# leaks into ordinary paths. Counted here, reported by oss_synth.py.
set rst_d 0
set rst_src {}
foreach rp {arst_n rst_n} {
  if {[llength [get_ports -quiet $rp]] > 0} { lappend rst_src [get_ports $rp] }
}
if {[llength $rs] > 0} {
  foreach p [get_pins -quiet -of_objects $rs] {
    if {[get_property $p direction] eq "output"} { lappend rst_src $p }
  }
}
foreach src $rst_src {
  foreach e [get_fanout -from $src -flat -endpoints_only] {
    set n [get_full_name $e]
    # the synchronizer's own second stage is a data pin by design
    if {[string match "*/D" $n] && ![string match "*u_reset_sync*" $n]} { incr rst_d }
  }
}
puts "STA_RESET_DATA_PINS $rst_d"

# Ports are bit-blasted after flattening (`m_axi_wdata[10]`), so direction comes
# from the tool, not from the name suffix.
proc data_inputs {} {
  set r {}
  foreach p [all_inputs] {
    set n [get_full_name $p]
    if {[regexp {^(clk|rst_n|arst_n)(\[.*\])?$} $n]} { continue }
    lappend r $p
  }
  return $r
}
proc data_outputs {} { return [all_outputs] }

if {$DRIVER ne ""} {
  set_driving_cell -lib_cell $DRIVER [data_inputs]
}
set_load $LOAD_PF [data_outputs]

# Every budget is a fraction of the period, so all of them move with it.
#   clock uncertainty   5% + 5 ps, standing in for the clock tree
#   default I/O         40% each way, neighbour unknown
#   MAC stream inputs   25%
# The arrays have their own clock-to-output and setup in the black-box Liberty.
proc constrain {P} {
  create_clock -name clk -period $P [get_ports clk]
  set_clock_uncertainty [expr {$P * 0.05 + 0.005}] [get_clocks clk]
  foreach p [data_inputs]  { set_input_delay  [expr {$P * 0.40}] -clock clk $p }
  foreach p [data_outputs] { set_output_delay [expr {$P * 0.40}] -clock clk $p }
  foreach p [data_inputs] {
    if {[string match "s_axis_rx_t*" [get_full_name $p]]} {
      set_input_delay [expr {$P * 0.25}] -clock clk $p
    }
  }
}

# Smallest period at which this netlist meets timing. The gates do not change,
# only the constraints, so slack rises monotonically with the period and a
# bisection finds the crossing. $PERIOD is only the starting guess.
proc slack_at {P} {
  constrain $P
  return [sta::worst_slack -max]
}
set hi $PERIOD
while {[slack_at $hi] < 0} { set hi [expr {$hi * 2.0}] }
set lo 0.0
while {($hi - $lo) > [expr {$hi * 0.0005}]} {
  set mid [expr {($hi + $lo) / 2.0}]
  if {[slack_at $mid] < 0} { set lo $mid } else { set hi $mid }
}
set PERIOD $hi
constrain $PERIOD

# OpenSTA has no `redirect`; everything goes to stdout and oss_synth.py saves
# the transcript as sta.rpt.
puts "==== report_checks -path_delay max ===="
report_checks -path_delay max -group_path_count 5 -digits 4 \
              -fields {slew capacitance fanout}
puts "==== report_checks -path_delay min ===="
report_checks -path_delay min -group_path_count 2 -digits 4
puts "==== unconstrained ===="
report_checks -unconstrained -digits 4
puts "==== summary ===="
report_tns -digits 4
report_wns -digits 4
report_worst_slack -max -digits 4
report_units

puts "STA_MIN_PERIOD_NS $PERIOD"
exit 0
