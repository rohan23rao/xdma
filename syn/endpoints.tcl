# Worst slack per endpoint, for finding the next critical path after the
# first. Run by hand:
#
#   STA_LIB=<lib> STA_NETLIST=out/<run>/netlist.v STA_TOP=<top> \
#   STA_PERIOD_NS=<period> [STA_BB_LIB=out/<run>/blackbox.lib] \
#   sta -no_init -no_splash -exit endpoints.tcl | scripts/group_endpoints.py
#
# Same constraints as sta.tcl at the given period.
set LIB $env(STA_LIB); set NETLIST $env(STA_NETLIST); set TOP $env(STA_TOP)
set P $env(STA_PERIOD_NS)
read_liberty $LIB
set_cmd_units -time ns -capacitance pf -resistance kohm -voltage v
if {[info exists env(STA_BB_LIB)] && [file exists $env(STA_BB_LIB)]} { read_liberty $env(STA_BB_LIB) }
read_verilog $NETLIST
link_design $TOP
foreach rp {arst_n rst_n} {
  if {[llength [get_ports -quiet $rp]] > 0} { set_false_path -from [get_ports $rp] }
}
set rs [get_cells -quiet *u_reset_sync*]
if {[llength $rs] > 0} { set_false_path -from $rs }
create_clock -name clk -period $P [get_ports clk]
set_clock_uncertainty [expr {$P * 0.05 + 0.005}] [get_clocks clk]
foreach p [all_inputs] {
  set n [get_full_name $p]
  if {[regexp {^(clk|rst_n|arst_n)(\[.*\])?$} $n]} { continue }
  set f [expr {[string match "s_axis_rx_t*" $n] ? 0.25 : 0.40}]
  set_input_delay [expr {$P * $f}] -clock clk $p
}
foreach p [all_outputs] { set_output_delay [expr {$P * 0.40}] -clock clk $p }
report_checks -path_delay max -group_path_count 4000 -unique_paths_to_endpoint \
              -format end -digits 3
exit 0
