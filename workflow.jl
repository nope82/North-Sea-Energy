import TulipaEnergyModel as TEM
using DuckDB
using DataFrames
using TulipaClustering
using TulipaIO
using Xpress
import MathOptInterface as ME
using JuMP;
value

include("functions.jl") # Fixes the variables from the solution of the first run of the model, to be used in the second run of the model with fixed investment variables.

# Create connection to the data folder for Tulipa inputs:
con = DBInterface.connect(DuckDB.DB)

# Define the input and output directories for the Tulipa model:
input_dir = get(ENV, "TULIPA_INPUT_DIR", "tulipa_input_north_sea_2026_obz_C3")
output_dir = get(ENV, "TULIPA_OUTPUT_DIR", "tulipa_output_north_sea_2026_obz_C3")
output_dir_fix = get(ENV, "TULIPA_FIXED_OUTPUT_DIR",
    "tulipa_output_prices_north_sea_2026_obz_C3_fixed_investment")

# if output_dir does not exist, create it
if !isdir(output_dir)
    mkpath(output_dir)
end
# if output_dir does not exist, create it
if !isdir(output_dir_fix)
    mkpath(output_dir_fix)
end
# Read the Tulipa input data from the CSV files in the input directory: 
TulipaIO.read_csv_folder(con, input_dir)

#TulipaClustering.dummy_cluster!(con; layout = TulipaClustering.ProfilesTableLayout(year = :milestone_year)) # Required to transform year -> milesotne year
TEM.populate_with_defaults!(con)


# If you want to specify the optimizer and parameters:
#optimizer_parameters = Dict("output_flag"=> true, "log_file"=> "HiGHS_log_1h.log",)
optimizer_parameters = Dict("CROSSOVER" => 0, "DEFAULTALG" => 4, "logfile" => "Xpress_log.log", "MAXTIME" => 14400)

# Solve the model...
energy_problem = TEM.run_scenario(con; output_folder=output_dir, optimizer=Xpress.Optimizer, optimizer_parameters=optimizer_parameters)
if JuMP.termination_status(energy_problem.model) == MOI.INFEASIBLE
    JuMP.compute_conflict!(energy_problem.model)
    iis_model, reference_map = JuMP.copy_conflict(energy_problem.model)
    print(iis_model)
end

# Variables to fix:
vars_to_fix = [:assets_investment, :assets_investment_energy, :flows_investment, :assets_decommission]

# 1. Read all solution values first, before any variable is fixed
solution_values = Dict{Symbol,Any}()
for var_symbol in vars_to_fix
    solution_values[var_symbol] = JuMP.value(energy_problem.variables[var_symbol].container)
end

# 2. Now fix all variables using the cached values
for var_symbol in vars_to_fix
    var_to_fix = energy_problem.variables[var_symbol].container
    val_to_fix = solution_values[var_symbol]
    for (v, val) in zip(var_to_fix, val_to_fix)
        JuMP.fix(v, val; force=true)
    end
end

#Update optimizer parameters for the fixed investment model:
JuMP.set_optimizer_attributes(energy_problem.model, "CROSSOVER" => 1, "DEFAULTALG" => 4, "logfile" => "Xpress_log_fixed_inv.log")

TEM.solve_model!(energy_problem)
TEM.save_solution!(energy_problem)
TEM.export_solution_to_csv_files(output_dir_fix, energy_problem)


# OPTIONAL: Check for infeasibility:
"""
if termination_status(energy_problem.model) == MOI.INFEASIBLE
    println("The model is infeasible! Proceeding to conflict analysis...")
else
    println("The model is feasible or has another status.")
end

compute_conflict!(energy_problem.model)
iis_model, reference_map = copy_conflict(energy_problem.model)
print(iis_model)
"""



