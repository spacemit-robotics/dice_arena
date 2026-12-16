# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
cmake_minimum_required(VERSION 3.16)
project(dice_arena VERSION 0.2.0 LANGUAGES CXX)
include(GNUInstallDirs)
include(CTest)
foreach(directory IN ITEMS CMAKE_INSTALL_DATADIR CMAKE_INSTALL_BINDIR CMAKE_INSTALL_LIBDIR)
    if(IS_ABSOLUTE "${${directory}}")
        message(FATAL_ERROR "${directory} must be relative for a relocatable installation")
    endif()
endforeach()
set(GAME_DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena/game)

# Grasp, shake and placement execution belongs to this application, not a separate SDK package.
add_library(cup_task SHARED src/cup_task.cpp)
target_compile_features(cup_task PUBLIC cxx_std_17)
target_compile_options(cup_task PRIVATE -Wall -Wextra -Werror)
target_include_directories(cup_task PUBLIC $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
install(TARGETS cup_task LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR})
install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
install(DIRECTORY python/cup_shake DESTINATION python PATTERN "__pycache__" EXCLUDE)
set(cup_config_directory "/${CMAKE_INSTALL_DATADIR}/dice_arena/config")
file(RELATIVE_PATH CUP_DEVICE_PATH "${cup_config_directory}"
    "/${CMAKE_INSTALL_BINDIR}/manipulation-device")
file(RELATIVE_PATH CUP_PLAN_PATH "${cup_config_directory}"
    "/${CMAKE_INSTALL_DATADIR}/manipulation/examples/mock_device.yaml")
file(RELATIVE_PATH CUP_POLICY_PATH "${cup_config_directory}"
    "/${CMAKE_INSTALL_LIBDIR}/libcup_task.so")
configure_file(config/mock.install.json.in ${CMAKE_CURRENT_BINARY_DIR}/mock.json @ONLY)
install(FILES ${CMAKE_CURRENT_BINARY_DIR}/mock.json DESTINATION
    ${CMAKE_INSTALL_DATADIR}/dice_arena/config)
install(DIRECTORY algorithms calibration DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena
    USE_SOURCE_PERMISSIONS PATTERN "__pycache__" EXCLUDE)
install(DIRECTORY tools DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena
    PATTERN "__pycache__" EXCLUDE PATTERN "*.in" EXCLUDE PATTERN "*.cmake.in" EXCLUDE)
foreach(script IN ITEMS calibrate.sh calibrate_web.sh calibration_web_service.sh
        cup_shake.sh dice_arena_service.sh)
    install(PROGRAMS scripts/${script} DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena/scripts)
    # Older SDKs and service units invoke these paths. Keep existing launchers on upgrades.
    install(CODE "
        set(legacy \"\$ENV{DESTDIR}\${CMAKE_INSTALL_PREFIX}/${CMAKE_INSTALL_DATADIR}/dice_arena/${script}\")
        if(NOT EXISTS \"\${legacy}\" AND NOT IS_SYMLINK \"\${legacy}\")
            file(CREATE_LINK \"scripts/${script}\" \"\${legacy}\" SYMBOLIC)
        endif()
    ")
endforeach()

# The game as the original runs it: backend, web page and local MOSS-TTS with its models.
install(DIRECTORY game/backend game/web game/tts DESTINATION ${GAME_DESTINATION}
    USE_SOURCE_PERMISSIONS PATTERN "__pycache__" EXCLUDE)
install(FILES game/vision/yolov8_objdetect/README.md DESTINATION
    ${GAME_DESTINATION}/vision/yolov8_objdetect)

# Dice recognition, built where the SpacemiT inference runtime is installed (the K3), against the
# board OpenCV as the original build did.
find_path(DICE_SPACEMIT_ORT_ENV spacemit_ort_env.h)
if(DICE_SPACEMIT_ORT_ENV)
    if(NOT OpenCV_DIR)
        if(EXISTS /opt/opencv-spacemit/lib/cmake/opencv4/OpenCVConfig.cmake)
            set(OpenCV_DIR /opt/opencv-spacemit/lib/cmake/opencv4)
        elseif(EXISTS /opt/opencv-spacemit/lib/cmake/opencv5/OpenCVConfig.cmake)
            set(OpenCV_DIR /opt/opencv-spacemit/lib/cmake/opencv5)
        endif()
    endif()
    enable_language(CXX)
    add_subdirectory(game/vision/yolov8_objdetect)
    get_target_property(DICE_VISION_RPATH yolov8_camera BUILD_RPATH)
    set_target_properties(yolov8_camera PROPERTIES INSTALL_RPATH "${DICE_VISION_RPATH}")
    install(TARGETS yolov8_camera DESTINATION ${GAME_DESTINATION}/vision/yolov8_objdetect/bin)
else()
    message(STATUS "dice recognition not built: SpacemiT ONNX Runtime development files not found")
endif()

# Runtime assets are optional for a source-only Mock installation.
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/mediamtx/mediamtx")
    install(PROGRAMS mediamtx/mediamtx DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena/mediamtx)
else()
    message(STATUS "MediaMTX runtime asset is absent; game serving requires runtime resources")
endif()
install(FILES mediamtx/mediamtx.yml mediamtx/LICENSE DESTINATION
    ${CMAKE_INSTALL_DATADIR}/dice_arena/mediamtx)
install(FILES LICENSE NOTICE runtime_assets.json DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena)

install(DIRECTORY python/spacemit_dice_arena DESTINATION python PATTERN "__pycache__" EXCLUDE)
install(FILES tests/check_game.py tests/check_runtime.py tests/check_tts_startup.py
    DESTINATION ${CMAKE_INSTALL_DATADIR}/dice_arena/tests)
# Remove the generated legacy launcher during upgrades and preserve customized copies.
file(RELATIVE_PATH COMMAND_PREFIX_FROM_BINDIR "/${CMAKE_INSTALL_BINDIR}" "/")
set(COMMAND_NAME dice-arena)
set(COMMAND_MODULE spacemit_dice_arena.operator)
configure_file(tools/legacy_command.in legacy-dice-arena @ONLY)
file(SHA256 "${CMAKE_CURRENT_BINARY_DIR}/legacy-dice-arena" legacy_launcher_digest)
install(CODE "
    set(legacy \"\$ENV{DESTDIR}\${CMAKE_INSTALL_PREFIX}/${CMAKE_INSTALL_BINDIR}/dice-arena\")
    if(EXISTS \"\${legacy}\" AND NOT IS_SYMLINK \"\${legacy}\" AND NOT IS_DIRECTORY \"\${legacy}\")
        file(SHA256 \"\${legacy}\" installed_launcher_digest)
        if(installed_launcher_digest STREQUAL \"${legacy_launcher_digest}\")
            file(REMOVE \"\${legacy}\")
        endif()
    endif()
")

if(BUILD_TESTING)
    # The full Mock integration test runs against the installed manipulation component.
    find_program(MANIPULATION_DEVICE manipulation-device
        HINTS "${CMAKE_INSTALL_PREFIX}/${CMAKE_INSTALL_BINDIR}"
        DOC "Device executable for the full Mock integration test")
    set(cup_test_device "")
    if(MANIPULATION_DEVICE)
        set(cup_test_device "${MANIPULATION_DEVICE}")
    endif()
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_test(NAME dice_arena_resources
        COMMAND ${Python3_EXECUTABLE} -m unittest discover
        -s ${CMAKE_CURRENT_SOURCE_DIR}/tests -p "test_*assets.py")
    add_test(NAME dice_arena_service
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_service.py)
    add_test(NAME dice_arena_session
        COMMAND ${Python3_EXECUTABLE} -B ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_shared_session.py)
    add_test(NAME dice_arena_booth
        COMMAND ${Python3_EXECUTABLE} -B -m unittest discover
            -s ${CMAKE_CURRENT_SOURCE_DIR}/tests -p "test_booth*.py")
    add_test(NAME dice_arena_cup_contract
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_cup.py)
    set_tests_properties(dice_arena_cup_contract PROPERTIES TIMEOUT 30)
    set_property(TEST dice_arena_cup_contract PROPERTY ENVIRONMENT
        "CUP_TASK_LIBRARY=$<TARGET_FILE:cup_task>"
        "MANIPULATION_DEVICE=${cup_test_device}"
        "PYTHONDONTWRITEBYTECODE=1")
    add_test(NAME dice_arena_calibration
        COMMAND ${Python3_EXECUTABLE} -m pytest -q -p no:cacheprovider
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/calibration)
    set(calibration_environment "PYTHONPATH=${CMAKE_CURRENT_SOURCE_DIR}" "PYTHONNOUSERSITE=1"
        "PYTHONDONTWRITEBYTECODE=1" "MANIPULATION_PREFIX=${CMAKE_INSTALL_PREFIX}")
    set_tests_properties(dice_arena_calibration PROPERTIES TIMEOUT 300
        ENVIRONMENT "${calibration_environment}")
    add_test(NAME dice_arena_algorithms
        COMMAND ${Python3_EXECUTABLE} -m pytest -q -p no:cacheprovider
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/algorithms)
    set(algorithm_environment "PYTHONPATH=${CMAKE_CURRENT_SOURCE_DIR}/algorithms"
        "PYTHONNOUSERSITE=1" "PYTHONDONTWRITEBYTECODE=1")
    set_tests_properties(dice_arena_algorithms PROPERTIES TIMEOUT 600
        ENVIRONMENT "${algorithm_environment}")
endif()
