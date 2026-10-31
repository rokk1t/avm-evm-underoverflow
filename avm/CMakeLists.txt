cmake_minimum_required(VERSION 4.4.3)
set(CMAKE_OSX_ARCHITECTURES "x86_64" CACHE STRING "")

execute_process(
	COMMAND xcrun --show-sdk-path
	OUTPUT_VARIABLE MACOS_SDK_PATH
	OUTPUT_STRIP_TRAILING_WHITESPACE
)
set(
	CMAKE_CXX_FLAGS_INIT
	"-isystem ${MACOS_SDK_PATH}/usr/include/c++/v1"
)

project(IMS CXX)
set(CMAKE_CXX_STANDARD 17)
set(IMS_HOME "${CMAKE_CURRENT_SOURCE_DIR}")
set(CMAKE_PREFIX_PATH
	"${CMAKE_CURRENT_SOURCE_DIR}/deps/z3/macos-x86_64"
)

find_library(Z3_LIBRARIES NAMES z3 DOC "Z3 libraries" REQUIRED)

if (ENABLE_TESTS)
	add_compile_options(-DWITH_TESTS)
endif ()


include_directories(${IMS_HOME}/include ${IMS_HOME}/include/clew)
file(GLOB IMS_SOURCES "${CMAKE_BINARY_DIR}/*.cpp")


link_directories(${IMS_HOME}/lib)
add_executable(ims ${IMS_SOURCES})
target_link_libraries(
	ims
	${LIB}
	dsz3
	btsolver
	aproj
	common
	eval
	beh
	engine
	dspt
	ds
	aps
	${Z3_LIBRARIES}
	${CMAKE_DL_LIBS}
)

get_filename_component(Z3_LIBRARIES_DIR "${Z3_LIBRARIES}" DIRECTORY)
set_target_properties(ims PROPERTIES
	BUILD_RPATH "${Z3_LIBRARIES_DIR}"
	INSTALL_RPATH "${Z3_LIBRARIES_DIR}"
)
add_custom_command(TARGET ims POST_BUILD
	COMMAND install_name_tool -change libz3.dylib @rpath/libz3.dylib $<TARGET_FILE:ims>
)
