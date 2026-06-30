# AquaVision: A PyQt-Based Tool for GRACE-Based Groundwater Basin Analysis

## Overview

AquaVision is a Python desktop application developed using **PyQt5** to analyze and visualize groundwater storage changes across India's river basins using **GRACE (Gravity Recovery and Climate Experiment)** satellite-derived **Terrestrial Water Storage Anomaly (TWSA)** data.

The application provides an interactive map interface, basin-wise groundwater analysis, time-series visualization, statistical summaries, and data export features for researchers, students, and water resource professionals.

---

# Features

- Interactive India River Basin Map
- Basin-wise Groundwater (TWSA) Analysis
- Time-Series Visualization (2002–2025)
- Multi-Basin Comparison
- Basin Statistics
- Latitude & Longitude Based Analysis
- State & District Selection
- Rectangle-Based Spatial Selection
- Graph Export (PNG)
- Table Export (CSV)
- User-Friendly PyQt5 Interface
- Feedback Form

---

# Technologies Used

- Python
- PyQt5
- GeoPandas
- Shapely
- Xarray
- Matplotlib
- Pandas
- NumPy
- NetCDF4

---

# Project Structure

```
AquaVision/
│
├── data/
│   ├── india_basins.kml
│   ├── india_st.shp
│   ├── india_st.dbf
│   ├── india_st.shx
│   ├── india_ds.shp
│   ├── india_ds.dbf
│   ├── india_ds.shx
│   └── (Download the NetCDF dataset separately)
│
├── outputs/
│
├── main.py
├── requirements.txt
└── README.md
```

---

# Dataset

The **GRACE NetCDF dataset is NOT included** in this repository because it exceeds GitHub's file size limit.

## Download the Dataset

Download the **Satellite Terrestrial Water Storage (GRACE)** dataset from the **Copernicus Climate Data Store (C3S)**:

https://cds.climate.copernicus.eu/datasets/satellite-terrestrial-water-storage

Download the following file:

```
C3S_TWSA_GLOBAL_MONTHLY_200204_202509_v1.0.nc
```

After downloading, copy the file into the project's **data** folder.

Your folder should look like this:

```
data/
│
├── C3S_TWSA_GLOBAL_MONTHLY_200204_202509_v1.0.nc
├── india_basins.kml
├── india_st.shp
├── india_st.dbf
├── india_st.shx
├── india_ds.shp
├── india_ds.dbf
└── india_ds.shx
```

---

# Installation

Clone the repository

```bash
git clone https://github.com/your-username/AquaVision.git
```

Move into the project directory

```bash
cd AquaVision
```

Install the required packages

```bash
pip install -r requirements.txt
```

or

```bash
pip install PyQt5 geopandas shapely xarray matplotlib pandas numpy netCDF4
```

---

# Configure Dataset Paths

Open **main.py**.

Locate the dataset path variables.

Example:

```python
C3S_NC = r"data/C3S_TWSA_GLOBAL_MONTHLY_200204_202509_v1.0.nc"
BASIN_KML = r"data/india_basins.kml"
SHAPE_BASE = r"data"
```

Ensure these paths match your project structure.

---

# Run the Application

Run the following command:

```bash
python main.py
```

The AquaVision dashboard will launch.

---

# How to Use

### Basin Analysis

- Click on a river basin on the map.

OR

- Select a basin from the Basin Selection dropdown.
- Click **Plot Basin**.

The groundwater time-series graph will be displayed.

---

### Point Analysis

Select:

- Latitude
- Longitude

Click **Plot**.

The nearest GRACE grid cell will be analyzed.

---

### State/District Analysis

Select:

- State
- District

Click **Plot**.

The groundwater information for the selected location will be displayed.

---

### Rectangle Selection

Drag a rectangle over the map.

The application calculates:

- Mean TWSA
- Minimum TWSA
- Maximum TWSA

---

### Export Results

- **Save Graph** → PNG image
- **Save Table** → CSV file
- **Reset Table**
- **Clear Graph**

---

# Troubleshooting

### ModuleNotFoundError

Install the missing library.

Example

```bash
pip install geopandas
```

---

### FileNotFoundError

Verify that:

- The NetCDF dataset exists inside the **data** folder.
- The dataset paths inside **main.py** are correct.

---

### Blank Map

Wait a few seconds while the dataset loads.

Ensure all KML and shapefile components are present.

---

### Application Closes

Run the application from Command Prompt to view the complete error message.

---

# Data Sources

- Copernicus Climate Change Service (C3S)
- GRACE Satellite Mission
- India-WRIS
- Central Water Commission (CWC)

---

# Applications

- Groundwater Monitoring
- Water Resource Management
- Climate Change Studies
- Hydrological Analysis
- Environmental Research
- Academic Projects

---

# This project is developed for educational and research purposes.

